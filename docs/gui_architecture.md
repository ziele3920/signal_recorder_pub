# GUI Architecture

## Overview

The Signal Recorder desktop UI is a PyQt6 application layered on top of the backend orchestrator. It combines a Qt event loop, qasync integration for async backend calls, a four-view workflow, JSON-backed preset persistence, and a live preview renderer built with pyqtgraph.

Primary entrypoints:

- [run_gui.py](../run_gui.py)
- [src/gui/app.py](../src/gui/app.py)

The GUI is intentionally thin on business logic. The backend still owns device lifecycle, recording lifecycle, health monitoring, and preview batching. The GUI is responsible for preset editing, user flow, validation of user-supplied configuration, and rendering status and live previews.

The backend also owns automatic connection restoration after runtime stalls. The GUI only receives status updates (`device_stalled(device, stream)`, `device_recovered(device, stream)`) and keeps rendering preview updates once data resumes.

## Module Structure

### The shared look: `src/ui_common`

What every GUI app of this repository shares lives in [src/ui_common](../src/ui_common): the theme
(`theme.py`), the icons (`icons.py`, `assets/`), the dialogs, toasts, switch, chips and flow layout
(`widgets/`) and the remembered window state (`ui_state.py`). It imports no app, no backend and
no plugin, so another app (the recordings viewer) can use it as is;
[tests/test_package_boundaries.py](../tests/test_package_boundaries.py) checks it. The recorder's
own widgets stay in `src/gui/widgets`.

### Application bootstrap

[src/gui/app.py](../src/gui/app.py) provides `run()`:

- gives the process its own Windows taskbar button (`theme.set_windows_app_id()`), then creates
  `QApplication`
- applies the Graphite theme via [src/ui_common/theme.py](../src/ui_common/theme.py)
- creates `MainWindow`
- installs `QEventLoop` from qasync as the asyncio event loop
- runs the Qt/async loop for the lifetime of the process

[run_gui.py](../run_gui.py) is a minimal convenience launcher that imports and calls `run()`.

### Main window and workflow orchestration

[src/gui/main_window.py](../src/gui/main_window.py) is the workflow coordinator. `MainWindow` owns:

- a `QStackedWidget` containing four screens
- a `PresetStore` instance
- a `PluginsManager` instance
- an `OrchestratorBridge` instance
- the active `RecordingOrchestrator`
- cached per-stream signal metadata for live preview routing

Workflow views (`VIEW_HOME`, `VIEW_CONFIG`, `VIEW_CALIBRATION`, `VIEW_RECORDING`):

- `HomeView` — the configurations list (first screen)
- `ConfigView` — the configuration editor
- `CalibrationView`
- `RecordingView`

View transitions are explicit and controlled centrally through `_switch_view()`. Every end of a
session (Stop, a failed start, Back from calibration) returns to `HomeView`.

### View layer

#### HomeView

[src/gui/views/home_view.py](../src/gui/views/home_view.py) is the first screen. Left: a search
field (`_apply_filter`: name or device names, ignoring case; a filtered-out selection moves to the
first one shown), a `QListWidget` (`presetList`) whose items carry the preset name
(`Qt.UserRole`) and show a `PresetRow` (name, `preset_summary()` e.g. *2 devices · experiment bh*,
up to four device-type icons), **Add configuration** / **Edit configuration** / **⋯** / **Start
recording** (all but Add need a selection; all disabled while a start runs, `set_busy()`).
Double-click emits `edit_requested`, Enter on the list `start_requested`; the ⋯ button and a
right-click show `build_menu(name)`: Edit, Duplicate, Delete, Open output folder (only the
last stays enabled while busy). Right, in a scroll area: the name, the last recording
(`services/last_session.py`), **Open recordings**, output directory and experiment, a
`DeviceCard` per device (icon tile, name, plugin, stream chips in a `FlowLayout` — streams from
`preset_check.device_streams()` —, the plugin's description as tooltip) and the marker chips.
Each `DeviceCard` starts with a `Switch` (`use_switch`, `use_toggled(device, used)`) that chooses
the devices of the next start without changing the configuration: `HomeView._run_switches` keeps,
per preset name, only the devices whose switch differs from `DevicePreset.enabled` (pruned in
`set_presets` when the device or preset is gone or the configuration now agrees), for as long as
the app runs; the card dims its body and shows *not used* / *off for this run* / *on for this run*,
the devices heading shows *N OF M USED* and, while anything is switched, a note and **Reset**, and
the list row is rebuilt from `for_start(preset)` (*1 device this run*). Switches are disabled while
busy. `MainWindow._start_configuration` starts `home_view.for_start(preset)` (a deep copy with
the switches applied, checked by `start_problem` like any preset) and puts
`run_switches(name)` into the session manifest's `session.devices_switched_for_run`. Signals: `add_requested()`, `edit_requested(name)`,
`start_requested(name)`, `selection_changed(name)` (MainWindow remembers it as the last used
preset), `duplicate_requested(name)` (MainWindow saves *name (copy)*, *(copy 2)*, … and selects
it), `delete_requested(name)` (the same confirmation as the editor's Delete) and
`open_folder_requested(output_dir)` (MainWindow opens it with `QDesktopServices`, or says in a
toast that the first recording creates it).

Device icons and descriptions come from the plugins (`BaseDevice.ICON` — a Lucide name in
`assets/icons`, falling back to `activity` via `icons.device_icon()` —, `DESCRIPTION`,
`SIMULATOR`), read without creating a device by `PluginsManager.plugin_info(dir, class)`;
MainWindow keeps them in `plugin_info` and passes them to `HomeView.set_plugin_info()`.

[src/gui/services/last_session.py](../src/gui/services/last_session.py): `last_session(output_dir,
preset)` finds the newest `recording_*_session.json` whose `session.preset` is that preset (other
presets may share the folder; at most the newest 300 manifests; files not naming the preset are
skipped unparsed; unreadable ones ignored) and returns `LastSession(started_at, duration_s or None
if not stopped cleanly, files)` — the stream CSVs, markers CSV and manifest that still exist.
`summary()` gives the line shown. Results are cached per folder modification time, so a new
recording is seen at once.

[src/gui/services/preset_check.py](../src/gui/services/preset_check.py) holds what both screens
need without Qt: `start_problem(preset, validator)` returns the `(title, message)` of the first
reason a preset can't start (no device used, invalid/duplicate device name, a plugin rejecting
its settings, a missing experiment), and `device_streams(device, available, schema)` the streams
a row records (ticked ones; none stored = all the plugin offers; for table-defined streams such
as DT9800 the names in the table).

#### ConfigView

[src/gui/views/config_view.py](../src/gui/views/config_view.py) is the editor of one preset,
opened by `MainWindow._add_configuration()` / `_edit_configuration(name)` via
`edit_preset(preset, original_name, other_names)`.

Responsibilities:

- the preset's **Name** (unique ignoring case; a changed name renames it) and **Save** /
  **Cancel** / **Delete** in a footer (`editorFooter`) outside the scroll area
  (`save_requested(preset, original_name)`, `cancel_requested()`, `delete_requested(name)`);
  `has_unsaved_changes()` compares with a snapshot taken at `edit_preset()`; `dirty_changed(bool)`
  fires when that answer changes (every edit calls `_changed()`), and MainWindow shows
  **● Unsaved changes** in the header (`HeaderBar.set_note`) and asks Discard changes / Keep
  editing / Save before leaving with changes; `title()` is *Edit/New configuration* for the header
- edit output directory and experiment (the *general* panel)
- the devices: one `DeviceRow` card each
- the markers: one `MarkerRow` each
- render and store device settings generically, from what each plugin declares, in the
  Configure popup (`DeviceSettingsDialog`), which asks the plugin to check them as you type

ConfigView knows no device: every plugin declares its settings with `config_schema()` and checks
them with `validate_config()` (see [Device Configuration Model](#device-configuration-model)).
`MainWindow._load_plugins()` passes the declarations (`set_config_schemas()`) and
`PluginsManager.validate_config` (`set_config_validator()`) to the view.

A `DeviceRow` (`QFrame` role `card`, kept in `device_rows`) shows a `Switch`
([src/ui_common/widgets/switch.py](../src/ui_common/widgets/switch.py), a checkable button drawn as a pill:
used or not; off dims the rest of the card), the plugin's icon tile, the name as an inline
`QLineEdit`, the class name (tooltip: the plugin's description), the streams as chips
(`streams()` via `preset_check.device_streams()`, the kwargs JSON as tooltip), **Configure** and
a bin. It carries `plugin_data`, `kwargs_data` and `enabled_streams`; `to_preset()` builds its
`DevicePreset`. Its `changed`, `configure_requested(row)` and `remove_requested(row)` signals go
to the view. **Add device** opens the picker
([src/gui/widgets/device_picker.py](../src/gui/widgets/device_picker.py),
`choose_plugin(parent, plugins, plugin_info)`: a searchable list — name or description,
arrow keys in the search field, Enter or double-click adds — with each plugin's icon,
description and *hardware* / *simulator* tag from `PluginsManager.plugin_info()`).

A `MarkerRow` shows the number in a badge, the name as an inline `QLineEdit` (empty = the
number) and, for 1–9 (`MARKER_KEYS`), the key that sends it during recording.

**Configure** opens the device's popup (`_open_config_dialog(row)` →
[src/gui/views/device_settings_dialog.py](../src/gui/views/device_settings_dialog.py),
`DeviceSettingsDialog`) with up to three sections:

- **Streams to record** — one checkbox per stream the plugin can record, populated from each
  plugin's `available_streams()` (provided to the view via `set_stream_options()`). Plugins
  with an empty `AVAILABLE_STREAMS` (user-defined streams, e.g. `DT9800`) show no checkboxes
  and are exempt from the "no stream selected" start validation.
- **One section per table setting** — a declared setting with `columns` (currently the DT9800
  `channels`, titled "Channels / Streams") is edited in its own `QTableWidget`: one column per
  `TableColumn`, **Add &lt;row_label&gt;** (e.g. **Add channel**, the new row comes from the
  setting's `new_row`) and **Remove selected** buttons. `read_table()` only checks that each
  cell parses as its column's type (int, float or text); the values are checked by the plugin.
  When a plugin has no static streams, the card lists the values of the setting's
  `stream_name_column` (the channel names).
- **Settings** — one `QFormLayout` row per declared non-table setting: the label, and a field
  holding the editor (`field.editor`) with the setting's `help` under it (also the editor's
  tooltip); editors are typed by the setting's default (`build_setting_editor()` /
  `read_value_editor()`):
  - settings with `choices` (the Muse `preset`, the DT9800 `channel_type`) render as an
    editable `QComboBox` with a case-insensitive contains-matching `QCompleter`, so typing
    part of a name filters the dropdown; other text can still be typed
  - booleans render as checkboxes, ints as `QSpinBox`, floats as `CompactDoubleSpinBox` (six
    decimals, shown without trailing zeros), strings as line edits
  - a stored value of the wrong type (hand-edited preset) is replaced by the default in its
    editor
  - stored settings the plugin doesn't declare are kept and edited by value type (`build_value_editor()`);
    values without a dedicated editor fall back to a JSON-snippet line edit

Every editor, table and stream checkbox schedules `check_now()` 150 ms after a change: it reads
every editor back (a cell or JSON snippet that does not parse is a problem), asks the plugin's
`validate_config()` if everything parsed, and adds "Tick at least one stream to record." when a
device with stream checkboxes has none ticked. The problems are listed in a red box
(`problems_box`) and **OK** is disabled until there are none; `accept()` checks once more.
`settings()` / `streams()` give the result. (Tests: `qt_helpers.click_ok` runs `check_now()` first,
as the typing delay would.)

Value types are preserved on round-trip, so presets keep storing the same generic JSON kwargs.
The dialog result is stored on the `DeviceRow` and written to
`DevicePreset.enabled_streams` / `DevicePreset.init_kwargs` by `current_preset()`, then passed to
the device constructor at startup. When a row has no stored stream selection yet, all available
streams default to enabled (a single-stream device therefore needs no interaction). Start is
blocked if an enabled device has no stream ticked.

Validation rules before starting:

- at least one device must be enabled
- enabled devices' names must be valid per `src/naming.py:name_problem()` (non-empty, none of
  `< > : " / \ | ? *`, no control characters) and unique ignoring case, because they are part of
  the CSV file names and of the `device:stream:signal` preview keys. The backend enforces the
  same rule (`DevicesController.device_name_error()`), and `MainWindow` aborts the start if any
  enabled device is rejected rather than recording a subset. **Add device** names a new device after
  the plugin, appending `-2`, `-3`, … when that name is taken (`_unused_device_name()`)
- each enabled device's settings must pass its plugin's `validate_config()` (types of the
  declared settings plus the plugin's rules, e.g. Spectrum: at least one of `read_raw_signals` /
  `read_haemo_signals` on; DT9800: valid channel rows). This also catches presets edited by
  hand or never opened in the Configure popup; the problems are listed in an **Invalid device
  settings** warning

A new device (**Add device**) gets the declared settings with their defaults
(`_default_settings()`).

#### CalibrationView

[src/gui/views/calibration_view.py](../src/gui/views/calibration_view.py) presents calibration progress and results for devices that require calibration.

Responsibilities:

- one `CalibrationCard` per device (`cards`): `set_pending_devices(to_calibrate, ready=…,
  icons=…)` — MainWindow passes the devices that need no calibration as `ready` and each
  device's plugin icon (`_device_icons()`); `device_step(name, status)` (MainWindow forwards
  the orchestrator's `calibrate` progress steps) starts a card's spinner and time and ends it;
  `set_results(results, reasons)` marks Passed / Failed (MainWindow gives a failed device's
  report `summary` as the reason). Results: `waiting`, `calibrating`, `passed`, `failed`,
  `ready`
- while `set_in_progress(True)`: an indeterminate (moving) progress bar and an elapsed-seconds
  counter driven by a 1 s `QTimer`, which also ticks the cards' times
- show per-channel calibration results, one tab per device that provides a calibration report
  (`BaseDevice.get_calibration_report()`: a `summary` line plus a `columns`/`rows` table); a
  column named `Quality` gives a `QualityBar` (segments per class, `quality_counts()`), a legend
  (`quality_legend()`) and per-cell pills (`quality_pill()`: icon + text on the class's soft
  colour; the item keeps the value) for `good`/`moderate`/`bad`/`overexposed` (theme tokens
  `ok`/`warn`/`err`/`overexposed`; overexposed is white, as CortiView draws it)
- layout: a left column (status, device cards, report tabs, buttons) and a right card with a
  `QSvgWidget` showing the optional `picture_svg` (e.g. a channel map) of the selected report
  tab over the full height
- disable start until all required devices have calibrated successfully
- expose back, retry and start-recording actions to `MainWindow` (Back and Retry are disabled
  while calibrating; `MainWindow._back_to_config()` disconnects the devices behind the progress
  panel and switches to `HomeView`)

#### RecordingView

[src/gui/views/recording_view.py](../src/gui/views/recording_view.py) is everything around the
live plots (Pause/Resume and Stop are in the header bar, see below).

Responsibilities:

- the signals (`signals`, a shared `SignalTree` from
  [src/ui_common/widgets/signal_tree.py](../src/ui_common/widgets/signal_tree.py)): device › stream ›
  signal from the `device:stream:signal` keys (`set_signal_keys()`, all ticked), auto-tristate
  checkboxes on devices and streams, *N of M* counts, a filter (signal, stream or device name) and
  **All** / **None** acting on the listed signals; it sends `selection_changed(keys)` once per
  burst (a 0 ms timer, since ticking a device changes many items), which goes to
  `SignalPlotPanel.set_selected_signals()`; a right click sends `menu_requested(stream_ids, pos)`
  for the Y scale menu; `signal_count()`
- the marker tiles (`set_markers()`: a `MarkerTile` per marker — badge, name, key — in a
  two-column grid, then the Note tile): a click or the marker's key (1–9, `QShortcut`s on the
  view, active only while it is shown; a focused line edit keeps its typed digits) calls
  `send_marker(n)`, which flashes the tile and emits `marker_clicked(n)`
- the note field: `note_started()` at the first character (MainWindow takes the note's time
  then), `note_submitted(text)` on Enter, `note_cancelled()` when emptied or on Esc; **N** or the
  Note tile focus it (`focus_note()`)
- the recent list (`add_recent(text, when)`, newest first, 50 kept; `clear_recent()` at each
  recording start)
- banners above the plots: `show_reconnecting([(device, attempt, since)], others_recording)` and
  the paused banner with **Resume** (`set_pause_state()`, `resume_requested`)
- the collapsible side panel (`toggle_side_panel()`, the panel button and Ctrl+B,
  `side_panel_toggled(bool)`; MainWindow keeps it in `UiState` flag `recording_side_panel`)
- the plot settings: `x_window_spin` (s), `update_interval_spin` (ms) and `column_buttons`
  (1–4, exclusive), wired to `SignalPlotPanel` as before
- host `SignalPlotPanel` (not restyled)

Important behavior:

- pause toggles file persistence only; it does not stop acquisition or preview updates
- markers and notes are GUI-initiated: a marker captures `shared_clock.now()` (`pylsl.local_clock()`,
  the clock of the samples and of the automatic session events; for the CSV, via
  `orchestrator.add_marker()`) and `time.time()` (for the visual line) when it is sent; a note
  when its first character is typed. `SignalPlotPanel.add_marker_line()` draws a dashed
  `pg.InfiniteLine` on every plot — the visual position uses the wall-clock domain because the
  panel rebases all sample timestamps to `time.time()`

In the header bar while recording (`HeaderBar.set_session_controls(visible, paused)`, driven by
`_on_state_changed`): **Pause** / **Resume** (`_toggle_pause`) and **Stop** (`_ask_to_stop`:
`dialogs.confirm(… action="Stop", danger=True)`, then `_stop_recording`); the REC pill pulses
(`_pulse`, state `rec` / `rec-dim` every 700 ms). Each `DeviceChip` shows a `DeviceHealth`
([src/gui/services/device_health.py](../src/gui/services/device_health.py), from
`_refresh_runtime_status`): `ok`, `slow` (from the orchestrator's `on_stream_rate`, via the
bridge's `stream_rate`; a toast the first time) or `reconnecting` (from the stall until
`restore_succeeded`, with the attempt from `on_restore_attempt` / `restore_attempt`), and in its
tooltip each stream's measured rate (`RateMeter`: sample-count deltas of successive
`get_devices_status()` calls). MainWindow keeps `_reconnecting` (device → attempt, time of the
stall) and `_slow_streams`, and feeds the banner with `_show_reconnecting()`.

### Bridge layer

[src/gui/bridge/orchestrator_bridge.py](../src/gui/bridge/orchestrator_bridge.py) adapts backend callbacks to Qt signals.

Signals exposed:

- `state_changed(str)`
- `progress(str, dict)`
- `error(str)`
- `device_stalled(str, str)` — `(device_name, stream_name)`
- `device_recovered(str, str)` — `(device_name, stream_name)`
- `restore_failed(str)` / `restore_succeeded(str)` — `device_name`
- `restore_attempt(str, int, str)` — `(device_name, attempt, outcome)` after each reconnect attempt
- `stream_rate(str, str, int, bool)` — `(device_name, stream_name, percent, low)`: a stream became
  slow (below half its rate) or is back
- `preview_samples(str, str, list)` — `(device_name, stream_name, rows)`
- `device_notice(str, str)` — `(device_name, message)`; `MainWindow._on_device_notice` shows it in
  a sticky toast (title = the device), so it never blocks a running step and stays until closed
- `device_marker(str, str, float, int, str)` — `(device_name, stream_name, timestamp, number, name)`;
  `MainWindow._on_device_marker` draws it with `add_marker_line(timestamp + (time.time() −
  shared_clock.now()), str(number))`, like a marker button. Marker streams are skipped when the
  signal list is built (they are not plotted); `start_recording(marker_names=…)` passes the
  preset's marker names so the backend names the saved rows

This keeps the backend callback API independent from PyQt while ensuring UI updates stay on the Qt side of the boundary.

`device_stalled` and `device_recovered` do not perform recovery inside the GUI. Recovery is orchestrated in backend components and only surfaced as UI events.

### Preset model and persistence

[src/gui/models/presets.py](../src/gui/models/presets.py) defines:

- `DevicePreset`
- `RecordingPreset`
- `default_simulator_preset()`

Key points:

- `DevicePreset.init_kwargs` is intentionally generic (`dict[str, Any]`)
- `MarkerConfig` (a `number`/`name` pair) defines one configurable marker button
- `RecordingPreset` stores `output_dir`, `plot_window_s`, `plot_update_interval_ms` (kept for older presets; the plots' frame rate is now an app setting in `UiState`), `devices`, and `markers`
- the health check interval is a device setting (`init_kwargs["health_check_interval_s"]`, from
  `src/backend/device_settings.py`, rendered by `ConfigView` like any declared setting because
  `PluginsManager.config_schema` appends it); `RecordingPreset.from_dict` moves the
  session-wide `health_check_interval_s` of older presets into each device that has none
- `RecordingPreset.from_dict()` defaults `markers` to five numbered markers (`1`–`5`) when the
  key is absent, so preset files written before the markers feature still load
- `RecordingPreset.experiment_path` (default `""`: none) is the session's experiment launcher,
  edited in Session Settings (**Experiment**: line edit, **Browse**, **None**);
  `ConfigView._emit_start` refuses a path that `launcher_problem()` rejects ("Experiment not
  found")
- the model includes fields that are not all surfaced directly in `ConfigView`

[src/gui/services/experiment_launcher.py](../src/gui/services/experiment_launcher.py) runs the
session's experiment: `ExperimentLauncher.start(path)` ends the previous one, then runs the
`.bat`/`.cmd` through `cmd.exe /c` from its folder without a window (`CREATE_NO_WINDOW`, stdin
closed so a final `pause` returns), logging its output line by line (`[experiment <folder>]`); an
exit within 10 s is logged as an error (popup). `stop()` kills its whole process tree (psutil).
`MainWindow._arm_experiment()` runs after a successful start: it ends the previous experiment and
waits until every reading device with a signal stream has delivered preview rows
(`_on_preview_samples`), or `EXPERIMENT_DATA_TIMEOUT_S` (15 s, then a non-blocking warning names
the silent devices); `_launch_experiment()` then starts it and adds an `experiment_started`
marker. Stop only cancels a pending start; closing the window ends the experiment.

[src/gui/services/preset_store.py](../src/gui/services/preset_store.py) provides JSON-backed persistence in
`config/presets.local.json` (`LOCAL_PRESETS_FILE`), which is gitignored: one file per checkout, so
selecting, saving or starting a preset never changes a tracked file.

Store behavior:

- on first run it creates the local file as a copy of the tracked
  `config/recording_presets.json` (`SHIPPED_PRESETS_FILE`, the shipped presets, which the app never
  writes), or with `default_simulator_preset()` if that file is missing or unreadable
- stores a `last_used` preset name; `set_last_used_name()` skips the write when nothing changed and
  never raises (it is a convenience)
- supports list/get/save/delete operations; names match ignoring case
- **an unreadable file is never overwritten** (invalid JSON, merge-conflict markers, empty, not an
  object with a `presets` list): the store shows the shipped presets instead, sets `load_error`,
  and `save_preset()` / `delete_preset()` raise `PresetStoreError` until the file is fixed or
  deleted; a fixed file is picked up on the next read. `MainWindow` logs `problems()` at start-up
  (ERROR → popup) and shows `PresetStoreError` as a **Configuration not saved / not deleted** message
- a single preset entry that can't be parsed is hidden from the list (reported by `problems()`) but
  kept verbatim: save and delete edit the raw entries, so nothing in the file is lost
- writes are atomic: JSON goes to a temporary file in the same folder, is flushed and fsynced, then
  `os.replace`d over the old file (retried briefly if Windows holds the file); a failed write leaves
  the old file and no temporary file behind

## End-to-end Control Flow

### Startup and preset loading

1. `run()` creates `MainWindow`
2. `MainWindow.__init__()` creates views, bridge, store, and plugin manager
3. `_load_plugins()` pulls available device plugins from `PluginsManager`
4. `_reload_presets()` loads presets from `PresetStore` and selects the last-used preset when available

### Starting from the configurations list

When `HomeView` emits `start_requested(name)`, `MainWindow._start_configuration()` checks the
preset with `start_problem()` (a problem is shown as a warning and nothing starts), then
`_start_from_config()`:

1. disables the list's buttons and opens the progress panel for the enabled devices
   (`_open_progress("start", …, cancellable=True)`, see below)
2. schedules `_start_from_config_async()`
3. builds a new `RecordingOrchestrator`
4. registers backend callbacks through `set_callbacks()`
5. instantiates enabled devices via `PluginsManager.load_device_plugin()`, passing `enabled_streams`
6. calls `connect_all(auto_calibrate=False)`
7. refreshes per-stream signal metadata for preview routing
8. either:
   - switches to `CalibrationView` if calibration is pending, or
   - starts recording immediately

### Progress panel

[src/gui/widgets/session_progress.py](../src/gui/widgets/session_progress.py)
(`SessionProgressPanel`) is an overlay over the central widget: it dims the window, disables the
widgets it was given (`blocks=[header, stack]`) and shows a card with the flow's title, a line
for the session state (`set_state`, `STATE_TEXT`) and one row per device: a spinner, tick or
cross, the name, the step (`STEP_TEXT[(step, status)]`, *Waiting* before the first) and the
time since the panel opened (ticking every second while a step runs, frozen when it ends).
`open(title, devices, cancellable=)` / `close_panel()`; Cancel or Esc emits `cancel_requested`
(→ `_cancel_startup`, once).

The steps come from the backend: `DevicesController._fan_out` calls `on_device_step(device,
step, status)` around each device's call (step `connect`, `calibrate`, `start`, `stop`,
`disconnect`; status `started`, then `done` or `failed` — also when the call raised or was
cancelled); the orchestrator passes it on as `on_progress(f"{device}: {step} {status}",
{"device", "step", "status"})`, and `MainWindow._on_progress` gives those to
`progress_panel.device_step()` (other progress is only logged).

`MainWindow._open_progress(owner, …)` remembers which flow opened it: `"start"` (Start, and
Start Recording after calibration) or `"stop"` (Stop, Back, closing the window);
`_close_startup_dialog()` / `_close_stop_dialog()` close it only for their own flow, so e.g. a
start that ends while the window is closing doesn't hide the closing progress.

### Calibration routing

`MainWindow._run_calibration_async()`:

- sets the calibration view into an in-progress state
- awaits `orchestrator.calibrate_all()`
- reads `get_devices_status()` to build the per-device result map and collect each device's
  `calibration_report`
- updates the calibration table and the per-channel result tabs, and enables recording only on
  all-success
- on failure shows a **Calibration failed** dialog and **stays on the calibration screen**: the
  orchestrator keeps the devices connected (state `CONNECTED`), so **Retry Calibration** works and
  **Back** disconnects them

The calibration report is produced by the plugin inside its worker process, returned with the
`calibrate` RPC reply and stored on the `DeviceProxy`, so neither the orchestrator nor the GUI
contains device-specific calibration logic.

### Recording startup

`MainWindow._start_recording_async()`:

- awaits `orchestrator.start_recording()`; on failure the orchestrator has already stopped the
  devices that started, and `_release_devices_async()` disconnects them before the failure dialog
  returns to the configurations list, so no device stays held there
- refreshes signal-name caches
- configures `RecordingView`
- switches to the recording screen
- starts a 1 Hz status timer for elapsed duration and state refresh

### Preview ingestion path

Preview batches are emitted even while persistence is paused.

Path:

1. `RecordingController` batches preview rows (20 rows or 0.1 s, `preview_max_interval_s`) and
   turns each batch into one `(n, 1 + channels)` float array in the recording thread
   (`_preview_block`; a ragged batch stays a list of rows)
2. `RecordingOrchestrator` forwards those rows through `on_preview_samples`
3. `OrchestratorBridge.preview_samples` (`pyqtSignal(str, str, object)`) emits a Qt signal
4. `MainWindow._on_preview_samples()` maps rows to cached signal keys for that `(device, stream)`
5. `RecordingView.ingest_device_rows()` forwards them to `SignalPlotPanel`

`MainWindow` maintains `_stream_signal_names` and `_stream_signal_keys` (keyed by `(device_name, stream_name)`) so preview rows remain aligned with the active per-stream metadata.


## Live Preview Rendering

[src/gui/widgets/signal_plot_panel.py](../src/gui/widgets/signal_plot_panel.py) is the rendering engine for live previews.
Its parts are shared with the viewer in [src/ui_common/plots.py](../src/ui_common/plots.py):
`make_plot_item` (the plot's look; stacked: lane names and `LaneGridItem`), `YScaler`,
`nice_step`/`nice_bounds`, `TimeAxisItem` (labels from a `formatter`, the clock time by default),
`TimeGridItem`, `ShadeItem`, `LiveCurve`, `PlotSlot`, `lane_transform`, `corner_labels`,
`marker_line`, `hover_line`, `signal_color` and the gap/pause colours. The panel keeps what is
live: the buffers, the frame loop, the clock offsets, gaps found as samples arrive.

Key characteristics:

- built on pyqtgraph; in a `GraphicsLayoutWidget` inside the recording view's scroll area, one
  `PlotItem` per selected signal in 1–4 columns (`VIEW_GRID`), or one per stream with its
  selected channels in lanes (`VIEW_STACKED`, `set_view()`; see Stacked view below). Plots are
  keyed by a *plot key* (the signal key, or the stream id `device:stream`); curves, buffers and
  `YScaler`s stay per signal
- a frame loop (`_render_frame`, `frame_rate` 10/20/30 per second, `set_frame_rate()`): the window
  is `[now − DISPLAY_DELAY_S − window, now − DISPLAY_DELAY_S]` (0.3 s, longer than the batching
  on the way here) for **every** plot, so all show the same moment and scroll smoothly
- only the plots on screen are touched (`_visible_keys()`: their place in the layout intersects
  the scroll area's viewport, `_shown_rect()`; nothing while the panel is hidden or minimized).
  Each frame they get their new data (`setData` if dirty), the time range (`setXRange`, no
  `setXLink`: linked views cascaded every range change through the column and rebuilt every
  axis label) and the Y range; then `ViewBox.updateMatrix()` applies the ranges at once (else
  pyqtgraph paints twice). Plots off screen stay dirty and catch up when they come into view
- plots are made lazily: `set_selected_signals()` lays out light `PlotSlot` placeholders of the
  plot height; `_make_plot()` swaps in the real plot when its slot comes on screen (at most
  `PLOTS_MADE_PER_FRAME` per frame, kept afterwards). Making a `PlotItem` costs ~12 ms (its menus
  and four axes), so a 300-channel session starts in < 0.1 s instead of ~6 s
- curves are drawn at screen resolution: `setClipToView(True)` and peak downsampling
  (`setDownsampling(auto=True, method="peak")`); the finite check stays on (devices send NaN for
  missing values)
- calm Y: `YScaler` per plot — grows at once to a tidy range (`nice_bounds`, 8 % headroom),
  shrinks gradually (20 % of the way per frame once the range is 1.6× what the data needs) and
  returns None when nothing changed noticeably, so axes are not rebuilt. Per stream
  (`set_y_mode(stream_id, mode)`): `Y_AUTO`, `Y_SYMMETRIC` (around zero) or `Y_FIXED` (the
  current range); RecordingView offers them on a right-click in the signals
- a light grid: `TimeGridItem`, a few vertical lines at tidy seconds (about 5 per window)
  under the curve, `set_grid(bool)`; pyqtgraph's own grid was ~70 % of the painting
- markers (`add_marker_line(t, label)`, wall-clock time) are records; `_update_markers` draws a
  line on each made plot while the marker is inside the window and removes them after, and
  forgets markers older than the retention (lines used to accumulate for the whole session)
- each signal's `SignalBuffer` keeps only what can still be shown, `retention_seconds` = twice the
  window (at least 30 s), via `trim_before()`; appending a batch and dropping the oldest samples
  cost amortized O(1) per sample; storage is reallocated (never modified in place) because
  pyqtgraph keeps the arrays passed to `setData`
- non-interactive by design (mouse pan/zoom and plot menus off); pause dims the curves
- signal keys are stable identifiers `device_name:stream_name:signal_name`; the time axis labels
  only the last plot of each column (`_slot_places`: row, column, bottom)
- the look comes from `theme.TOKENS` (background, axes, text, markers in the accent colour,
  dashed) and `theme.plot_font()` (the UI font at `PLOT_POINT_SIZE`, 8.5 pt); curves are 1 px
  (Qt's fastest line; without antialiasing 1.3 px looked the same and painted ~25 % slower),
  one hue per device (`DEVICE_HUES`, away from the accent) and a lightness per channel
  (`_pen_color_for_signal`); the Y axis has a fixed width (`Y_AXIS_WIDTH`) so times line up
  down a column
- labels inside each plot instead of a title row: two `QGraphicsSimpleTextItem`s on the ViewBox
  (`_add_labels`, placed again on `sigResized`; a faint backing rect each; cached as pixmaps,
  `DeviceCoordinateCache`): the name top left, the value top right. Without the mouse the value
  is the latest finite one with its unit (`set_signal_units({key: unit})`, which MainWindow takes
  from the plugin's channel details, `signal_unit()`), renewed every `VALUE_REFRESH_S` (0.25 s);
  a text is only set when it changed
- shading (`ShadeItem`, one per plot, between the grid and the curve, hidden while there is
  nothing to shade): gaps — at append, a batch starting more than `GAP_PERIODS` sample periods
  (an average of each batch's median spacing, at least `GAP_MIN_S`) after the stream's last
  sample inserts a NaN (the curve breaks) and records the gap; stalls —
  `set_stream_stalled(stream_id, bool)` from MainWindow's `on_device_stalled` /
  `on_device_recovered`, shaded from the stream's last sample to now; pauses — `set_paused`
  records the paused intervals (amber). Records older than the retention are dropped each frame
- the hover readout: the scene's `sigMouseMoved` keeps the mouse position; each frame (and at
  each move) `_update_hover` puts an `InfiniteLine` at the time under the mouse on every plot on
  screen and shows each one's nearest sample there; the plot under the mouse adds the clock
  time. Leaving the viewport (an event filter) hides it

Measured on an i7-8665U (Qt raster, the GUI thread): 61 C23 channels used 63 % of a core at 4
refreshes per second before; at 10 fps now 17 % (300 channels 19 %, C23 + Berry + a 10-channel
ADC at 200 Hz 17 %), at 20 fps 22–32 %. The labels, shading and readout cost no measurable frame
update time and 3–10 % more painting (82 signals, 10 on screen); lower plots (more rows on
screen) were tried and dropped, since each plot on screen costs drawing time.

### Stacked view

`set_view(VIEW_STACKED)` drops the made plots (`_forget_plot`) and lays out one plot per stream
(`_relayout_stacked`), one column, the time labels under the last:

- lane *i* (top first) of a plot with *n* lanes spans y from n−1−i to n−i; the plot's Y range
  is fixed at [0, n]; the left axis (`STACKED_AXIS_WIDTH`) has a tick per lane centre with the
  channel's name (`lane_name`, cut at `LANE_NAME_CHARS`); `LaneGridItem` draws the borders
- each channel keeps its own `YScaler`; when its range changes, `_set_lane` scales and moves
  its curve into the lane with the curve's `QTransform` (no data copied), the range using
  `LANE_FILL` of the lane
- lane height = what the scroll area's viewport allows for all lanes, between `LANE_MIN_PX` and
  `LANE_MAX_PX`; the frame loop lays out again when the viewport height changes
  (`_screen_height`)
- only lanes on screen (`_visible_lanes`) get new data and ranges; the others are hidden and
  stay dirty. Curves are `LiveCurve`s, which skip pyqtgraph's per-range-change recomputation
  while hidden (pyqtgraph does it for every curve on each time-range move)
- changing the selection re-makes only the stream plots whose lanes changed; the hover readout
  names the lane under the mouse (`hovered_lane`); shading, markers and the time grid are per
  plot as in the grid (`stream_of(key)` gives a plot's stream either way)

Measured (frame bench, 82 signals, 1500×830): the grid updates + paints a frame in 4.9 + 6.3 ms
with 10 plots on screen; stacked in 7.6 + 8.0 ms with 35 lanes on screen — 3.5× the channels
for 1.4× the time. Whole-app CPU at 10 fps was about the same in both views (11–25 %). Making a
300-lane plot takes ~0.27 s, once, when switching to Stacked.

### Timestamp rebasing to wall clock

Different sources stamp samples in different clock domains (e.g. LSL `local_clock()` for
`MuseSAthena` and `SpectrumC23Sim`, a source-side wall clock for the Cortivision LSL outlet).
Because all plots share one time window, mixing domains directly would push some curves
outside the visible window entirely.

`SignalPlotPanel` therefore rebases every incoming timestamp to wall clock at ingestion
(`_stream_time_offset` / `_classify_domain_offset`):

- each stream's clock domain is classified by comparing its timestamps against `time.time()`
  (Unix) and `pylsl.local_clock()` (LSL); the offset is the pure clock difference for that
  domain — `0.0` for wall-clock sources, `time.time() - pylsl.local_clock()` for LSL sources
- streams in the same domain receive an **identical** offset, so genuine inter-stream
  alignment is preserved; offsets are deliberately *not* derived from batch arrival times,
  which would bake startup backlog/latency into a permanent relative shift
- timestamps matching no known domain fall back to anchoring the stream's newest sample to
  "now"; a staleness guard reclassifies a stream when its rebased time drifts (e.g. after a
  reconnect clock jump)
- rebasing affects display only — CSV persistence receives the raw timestamps untouched

## Theme and Styling

[src/ui_common/theme.py](../src/ui_common/theme.py) holds the whole look, the **Graphite** theme: one set of
tokens (`Tokens`, `GRAPHITE`: surfaces, borders, text, accent, ok/warn/error and their soft
backgrounds, radii) from which `apply_theme(app)` builds everything:

- Qt's **Fusion** style with a palette from the tokens (`build_palette()`)
- the style sheet (`build_stylesheet()`): buttons, fields, check boxes, lists and tables, scroll
  bars, tabs, menus, progress bars, group boxes, focus/hover/pressed/disabled states. Check marks
  and arrows are tinted copies of the icons written to the temp folder, because `url()` needs a file
- the font: Segoe UI Variable Text (Segoe UI on Windows 10) at 10 pt; `mono_font()` (Cascadia Mono /
  Consolas) for paths, `tabular(widget)` for digits of equal width (times, percentages, counts)
- a dark window frame (`QStyleHints.setColorScheme(Dark)`, Qt 6.8+) and the app icon
  ([src/ui_common/assets/app_icon.svg](../src/ui_common/assets/app_icon.svg))

Widgets never call `setStyleSheet` (a test enforces it); they get a property the style sheet
knows, via `theme.label(text, role)`, `theme.section_label(text)` (small upper-case heading) or
`theme.set_role(widget, role, state=…)`:

- `QLabel` roles `title`, `lead`, `section`, `caption`, `muted`, `overlay`; states `ok`, `warn`,
  `error`
- `QPushButton` roles `primary`, `danger`, `ghost`, and the flag `large` (`setProperty("large", True)`; not `size`, a built-in Qt property)
- `QLineEdit` state `error`; `QFrame` role `panel`

Icons: [src/ui_common/icons.py](../src/ui_common/icons.py) draws the Lucide outline icons in
[src/ui_common/assets/icons](../src/ui_common/assets/icons) (ISC licence, `LICENSE` there) from their SVG at
every size Qt asks for, tinted to the theme's text colour and muted when disabled.
`set_icon(button, name)` picks the colour from the button's role (white on primary, red on
danger). To add an icon, download it from `lucide-static` (same version) into that folder.

The plots take the theme too: `SignalPlotPanel` uses `theme.TOKENS` for its colours and
`theme.plot_font()` (the UI font at 8.5 pt) for its labels and tick numbers (see Live Preview
Rendering).

## Header bar, toasts and dialogs

`MainWindow`'s central widget is the header bar over the stack of screens; there is no status bar.

**Header bar** ([src/gui/widgets/header_bar.py](../src/gui/widgets/header_bar.py), `HeaderBar`):
the app icon and name, then where the user is (`set_location(*parts)`, set by
`_switch_view()`: *Configurations*, *Configurations › Edit/New configuration*, *‹preset› ›
Calibration*, *‹preset› › Recording*; the last part bold). On the right: one `DeviceChip` per
device (name, battery icon and level, tooltip; `set_devices(get_devices_status()["devices"])`),
the elapsed recording time `hh:mm:ss` (`set_elapsed(seconds | None)`, tabular digits), and the
session state as a pill (`set_state(state)`, from the bridge's `state_changed`; `STATE_LOOK`
maps each `SystemState` to a text and a theme state: busy states in the accent colour, ●
Recording red, ❚❚ Paused amber, Error red — text as well as colour). `_refresh_runtime_status`
(every second while recording) fills the time and chips; Stop clears them. The battery helpers
(`battery_state`, `battery_icon`, `battery_text`, `battery_tooltip`) are in
[src/gui/widgets/battery_status.py](../src/gui/widgets/battery_status.py): `warn` below
`LOW_PERCENT` 30, `error` below `CRITICAL_PERCENT` 15.

**Toasts** ([src/ui_common/widgets/toasts.py](../src/ui_common/widgets/toasts.py)): `ToastHost` floats in the
bottom-right corner of the central widget (repositioned on resize) and stacks up to
`MAX_TOASTS` toasts, newest at the bottom (the oldest non-sticky one goes first).
`MainWindow.toasts.show_toast(text, kind="info"|"success"|"warning"|"error", title=…,
sticky=…)`: a toast fades after 4.5 s (paused while the mouse is over it); a sticky one stays
until its × is clicked. Its text can be selected (e.g. to copy an address). Used for: saved /
deleted configuration, calibration successful, recording started / stopped (with the output
folder), the experiment waiting and started, a stream stalled / sending again, and — sticky —
plugin notices and "the experiment started although no data has arrived yet". Orchestrator
progress messages are only logged.

**Dialogs** ([src/ui_common/widgets/dialogs.py](../src/ui_common/widgets/dialogs.py)): one style for every
question and message. `MessageDialog(parent, title, text, kind=…, choices=[Choice(key, label,
role)], default=…, escape=…, details=…)` shows an icon in a tinted circle (`info`, `question`,
`warning`, `error`, `danger`), the title, the selectable text, optional details behind **Show
details** (monospace), and buttons named after their action; `.choice` is the chosen key (Esc /
× gives `escape`). Helpers: `inform()` (OK), `confirm(…, action=, danger=)` → bool (a dangerous
action is red and not the default), `choose()` → key. Used for: start problems, Configuration
not saved/deleted, **Delete configuration** (Cancel / Delete), **Unsaved changes** (Discard
changes / Keep editing / Save), a failed start (the last orchestrator error as details), the
editor's Name and Configure checks, and the error window (`_on_log_popup`: one non-modal
`MessageDialog` updated in place with `set_message()`). Tests drive them through
`dialogs.inform`/`confirm`/`choose` or `MessageDialog.exec`.

**Window state** ([src/ui_common/ui_state.py](../src/ui_common/ui_state.py)): `UiState(file)`
keeps the window geometry (size, position, maximised; `saveGeometry`/`restoreGeometry`) in an
app's own INI file (QSettings) in the checkout's `config/` folder (`CONFIG_DIR`); the recorder's is
the gitignored `config/ui_state.local.ini` (`main_window.UI_STATE_FILE`). `MainWindow` restores it at the end of
`__init__` and saves it when it closes; `flag(key)` / `set_flag(key, value)` remember on/off
choices such as a collapsed panel.

## Error Handling and UX Safeguards

`MainWindow` centralizes startup and workflow failures.

Current safeguards include:

- disabling Start while an async startup attempt is in flight
- surfacing connect/calibration/start failures in blocking dialogs (with the technical cause
  behind **Show details**)
- keeping the window responsive while stopping, going back or closing: the orchestrator does
  all waiting (thread joins, file flushing, ending workers) off the event loop, and `MainWindow`
  disposes with `await orchestrator.dispose_async()`
- never leaving devices connected behind the configurations list: a failed connect is undone by
  the orchestrator (`connect_all` disconnects every device), a failed start by
  `_release_devices_async()`, and leaving the calibration screen by **Back**
- keeping preview active during pause while persistence is disabled
- routing stop and pause actions through backend state checks

`ConfigView` is the first validation barrier, while `MainWindow` handles orchestration failures that occur after backend work begins.

## Device Configuration Model

Presets persist device-specific configuration as a generic JSON kwargs dict
(`DevicePreset.init_kwargs`). What can be configured is declared by the plugin, not by the GUI:

- `BaseDevice.config_schema()` returns one `ConfigField` per constructor kwarg
  ([src/plugins/devices/config_schema.py](../src/plugins/devices/config_schema.py)): `key`,
  `default` (its type selects the editor), optional `label`, `help` (tooltip), `choices`
  (dropdown suggestions), and for table settings `columns` (`TableColumn`s), `row_label`,
  `new_row` and `stream_name_column`
- `BaseDevice.validate_config(config) -> list[str]` returns user-facing problems; the base
  implementation checks the declared types, plugins add their rules. It runs in the GUI
  process (via `PluginsManager.validate_config`), so it must not touch hardware

Advantages:

- adding or changing a plugin's settings needs no GUI change
- a new declared setting appears in the Configure popup of existing presets with its default
- presets persist arbitrary constructor kwargs cleanly, and value types survive editing
- wrong values are reported in the editor's Configure popup, or by the list's Start, instead of failing in the device worker

Tradeoffs:

- `choices` are suggestions; a value the device can't accept must be rejected by its
  `validate_config()`
- table cells support int, float and text columns

Current declared settings:

- `SpectrumC23Lsl`
  - `read_raw_signals`
  - `read_haemo_signals`
- `SpectrumC23Sdk`
  - `api_host`
  - `api_port`
  - `template_path`
  - `calibration_timeout`
  - `read_raw_signals`
  - `read_haemo_signals`
- `SpectrumC23Sim`
  - `sampling_rate`
  - `read_raw_signals`
  - `read_haemo_signals`
- `MuseSAthena`
  - `address`
  - `preset`
- `DT9800`
  - `board_name`
  - `channel_type`
  - `channels` (edited via the dedicated channels table, one default row seeded)

`MuseSAthena` selects which sensors to record through the **Configure** popup's stream checkboxes
(`EEG`, `ACCGYRO`, `OPTICS`); its `preset` kwarg renders as a searchable dropdown (choices from
`MuseSAthena.PRESETS`, default `p1041`). One device row represents one physical headset; every ticked stream is read
over a single BLE connection as its own `DeviceStream`, and the device resolves each stream's signal
names only after the recording startup path attaches to that stream's LSL outlet.

`DT9800` defines its streams through the **Channels / Streams** table instead of stream
checkboxes: each table row (analog input, name, voltage range, value rescale, sampling rate)
becomes one `DeviceStream`/CSV, so `enabled_streams` stays empty for this plugin and the
configuration summary lists the channel names. The table contents round-trip to the `channels`
kwarg in `DevicePreset.init_kwargs` as a plain list of dicts, keeping preset JSON generic.

## Maintenance Notes

When extending the GUI:

1. keep workflow transitions centralized in `MainWindow`
2. keep device-specific settings and rules in the plugin (`config_schema()` /
   `validate_config()`); the Configure dialog renders them generically, so never add per-device
   code to `ConfigView`
3. preserve the backend-to-Qt bridge boundary instead of calling widgets directly from backend threads
4. update this document, the README, and the end-user manual together when controls or workflows change