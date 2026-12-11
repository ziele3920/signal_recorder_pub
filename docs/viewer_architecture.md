# Signal Viewer — Architecture

The viewer is a separate PyQt6 app in the same repository as the recorder. It shares the
recorder's look but none of its code paths: it reads finished recordings from disk.

```
run_viewer.py ─► src/viewer  ──uses──►  src/ui_common     (theme, icons, dialogs, plot parts, signal tree)
                      │
                      └────uses──►  src/recording_io  (reading recordings, any format)

run_gui.py ───► src/gui (recorder) ─uses─► src/ui_common
```

## Package rules

[tests/test_package_boundaries.py](../tests/test_package_boundaries.py) checks the imports:

| Package | May not import |
| --- | --- |
| `src/ui_common` | `src.gui`, `src.backend`, `src.plugins`, `src.viewer`, `src.recording_io` |
| `src/recording_io` | the apps, the backend, the plugins, `src.ui_common`, PyQt6 |
| `src/viewer` | `src.gui`, `src.backend`, `src.plugins` |

So the viewer never depends on how the recorder works inside, only on what it writes, and the
readers can be used without Qt (scripts, notebooks).

## `src/ui_common`: the shared look

- `theme.py`, `icons.py`, `assets/`: the Graphite theme and Lucide icons (see
  [gui_architecture.md](gui_architecture.md), "Theme and Styling"). `apply_theme(app, window_icon=)`
  and `set_windows_app_id(app_id)` take each app's own icon and taskbar ID.
- `widgets/`: `dialogs`, `toasts`, `switch`, `chips`, `flow_layout`, `segments` (segmented buttons and
  the single toggle of the plot toolbars) and `signal_tree.SignalTree` (device › stream › signal with
  counts, filter, All/None; `selection_changed(keys)`, `menu_requested(stream_ids, signal_key, pos)`).
- `plots.py`: what every plot is made of: `make_plot_item` (the look; stacked lanes with names and
  `LaneGridItem`), `YScaler` and `nice_bounds`, `TimeAxisItem(formatter=)`, `TimeGridItem`,
  `ShadeItem`, `PlotSlot`, `lane_transform`, `corner_labels`, `marker_line`, `system_line`,
  `hover_line`, `signal_color` and the gap / pause / slow colours.
- `formatting.py` (`format_length`, `format_when`) and `ui_state.py` (`UiState(file)`, `CONFIG_DIR`).

## `src/recording_io`: reading recordings

### The model ([model.py](../src/recording_io/model.py))

Format-neutral, frozen dataclasses:

- `Session`: `id`, `folder`, `format`, `devices`, `events`, `spans`, `start_time`, `end_time`,
  `unix_offset`, `started_at`, `title`, `files`, `problems` (sentences for the user), `extra`;
  helpers `streams(kind)`, `stream(id)`, `signal_keys()`, `time_range()`.
- `Device` › `Stream` (`kind` `signals` or `markers`, `channels`, `sampling_rate_hz`, first/last
  time, sample count; `id` = `device:stream`, `signal_key(channel)` = `device:stream:signal`) ›
  `Channel` (`name`, `unit`, `details`).
- `Event`: `time`, `category` (`marker`, `note`, `system`: the three groups the viewer shows or
  hides), the format's own `kind`, `number`, `text`, `source` (`device:stream`), `label` (short, for a
  line on the plots; empty: no line) and `description` (`describe()`).
- `Span`: `start`, `end`, `kind` (`pause`, `stall`, `slow`), `source` (`device:stream`, or empty for
  the whole session), `description`.
- `StreamData`: `times` (float64, sorted) and `values` (float32, one column per channel, NaN where
  missing); `between(start, end)`.

All times are seconds on the session's own clock (for the recorder: the shared clock,
`pylsl.local_clock`). `start_time` is when the recording started; `unix_offset` turns a time into
unix time when the format knows it.

### The interface ([base.py](../src/recording_io/base.py), [registry.py](../src/recording_io/registry.py))

```python
class SessionReader(ABC):
    FORMAT = "…"                                   # for people
    @classmethod
    def probe(cls, path) -> bool: …                # quick: is this a file of a session I can read?
    def __init__(self, path): …                    # opens the session (no samples yet)
    session: Session                               # property
    def read(self, stream_id, start=None, end=None, progress=None) -> StreamData: …
    def close(self): …
```

`open_session(path)` asks each class in `registry.READERS` in turn and opens the session with the
first whose `probe` accepts the file; `RecordingError` carries messages for the user. `read` may run
on a worker thread and reports `progress(fraction)`; raising from `progress` stops it (the viewer's
loader does that when the window closes).

### The recorder's sessions ([signal_recorder.py](../src/recording_io/signal_recorder.py))

What a Signal Recorder session means is the same in every output format, so it lives in
`SignalRecorderReader` (and module functions) that the CSV and XDF readers build on: the manifest
(`signal_recorder.session` version 1) gives devices, streams, channels, rates, the clock pair and
the preset (`_from_manifest`; each format says with `_signal_channels` whether and with which
channels a stream can be read); `make_event` / `describe` turn a markers row (time, type, number,
name) into an `Event` with its label and description; `spans_of` pairs pause/resume,
stalled/recovered and rate_low/rate_ok into spans.

### CSV ([signal_recorder_csv.py](../src/recording_io/signal_recorder_csv.py))

`SignalRecorderCsvReader` reads what `RecordingController` writes (see the README's "Output Format"):
`recording_<date>_<time>_<device>_<stream>.csv` per stream, `…_markers.csv`, `…_session.json`
(`signal_recorder.session` version 1).

- `probe`: the name starts with `recording_<8 digits>_<6 digits>_`, and the session file is
  version 1 (another version is left to another reader), or there is no session file but at least
  one stream CSV.
- From the session file: devices, streams, channels with their details (unit from
  `details.unit`), rates, first/last times and row counts, the clock pair (start, end, unix
  offset), the preset (`title`). A stream whose CSV is missing is left out; a CSV whose columns
  differ from the session file is shown with its own columns; both become `problems`.
- Without a session file: the streams come from the CSV names (device = name up to the last `_`,
  since stream names have none) and headers; first/last times from the files' first and last rows.
- Events from the markers CSV; `describe(kind, number, name)` gives each known type its label and
  description; `pause`/`resume`, `stalled`/`recovered` and `rate_low`/`rate_ok` (per stream) are
  paired into spans, an open one runs to the end. `marker` and `device_marker` are `marker`, `note`
  is `note`, every other type (`experiment_started`, `reconnect`, …) is `system`.
- `read` loads a whole CSV once with pandas in chunks (`CHUNK_VALUES` values each, progress after
  each), times as float64 and values as float32, drops rows without a time, sorts if needed, keeps
  it in memory and returns the window asked for. A cut-short last line (not stopped cleanly) is
  read as far as it goes.

### XDF ([signal_recorder_xdf.py](../src/recording_io/signal_recorder_xdf.py), chunks in [xdf.py](../src/recording_io/xdf.py))

`SignalRecorderXdfReader` reads `.xdf` files (first in `READERS`):

- `probe`: the suffix `.xdf` and the file starts with `XDF:`.
- Opening runs `xdf.scan`: every chunk's place without decoding samples (headers and footers are
  parsed; a damaged part is skipped to the next boundary chunk, a file cut in the middle of a chunk
  is read to its last whole chunk; both become `problems`).
- The recorder's file (a `Session` stream of type `SessionInfo`): the newest `Session` sample is the
  manifest (completed at Stop; only the start's when not stopped cleanly), read like the CSV
  session's; signal streams are the XDF streams named `device:stream` (missing ones and other
  channels become `problems`); events from `Events` (type, number, name).
- Another program's file (no `Session`): a device per numeric stream (named by the stream; `:`
  and characters not allowed in names become `_`), the stream named by its type, channels from
  `desc/channels/channel` (label, unit); each string stream of type `Markers` gives `marker` events
  (first channel's text); first/last time and count from the footer.
- `read` decodes the stream's chunks once (`xdf.decode_numeric`: one numpy view per chunk when every
  sample has its time stamp, else sample by sample, a missing time stamp following the previous one
  at the nominal rate), progress after each chunk, values float32, kept in memory.
- `session_manifest(path, preset)` gives the newest manifest of a recorder XDF file; the recorder's
  configurations list uses it for "last recording" (deciding the configuration from the start's
  manifest first).

### HDF5 ([signal_recorder_hdf5.py](../src/recording_io/signal_recorder_hdf5.py), layout and builder in [hdf5.py](../src/recording_io/hdf5.py))

`SignalRecorderHdf5Reader` (first in `READERS`) reads the recorder's `.h5`: `probe` = suffix `.h5`/
`.hdf5`/`.snirf` (a file with a SNIRF group renamed for SNIRF tools) and the root attribute `format` =
`signal_recorder.hdf5`; the `/nirs` groups are not read (the same data is in `/streams`); the session from the `manifest`
attribute (as the other recorder formats), streams from `/streams/<device>/<stream>` (channel names
from its attributes), events from `/events`. `read` reads the stream's `time` and only the window's
rows of `values`, in slices (`SLICE_VALUES`, progress after each), without keeping anything:
the first format that reads windows from disk. `files()` returns `/files`.

### SNIRF ([snirf.py](../src/recording_io/snirf.py))

`SnirfReader` reads `.snirf` files of any program (CortiView, Homer3, MNE…); it comes after the
recorder's HDF5 reader, which keeps the recorder's own files renamed `.snirf`.

- `probe`: the suffix `.snirf`, an HDF5 file with a `/nirs` (or `/nirs1`…) group.
- A device per `/nirs` group, named from `metaDataTags` `Model` and `SerialNumber` (else `NIRS`,
  numbered when names repeat); its scalar tags are the device's `info` (array tags such as
  CortiView's `device_timestamp` are left out); `SubjectID` is the session's title unless it is
  empty, `default`, `unknown` or `anonymous`; `MeasurementDate` + `MeasurementTime` give
  `started_at` and `unix_offset` (local time when the time has no zone).
- A stream per `data` block: `Intensity` when every channel has `dataType` 1, `Hb` when every
  `dataTypeLabel` is HbO/HbR/HbT, else `Processed` (numbered when repeated). Channels from
  `measurementList{i}` (or SNIRF 1.1's compact `measurementLists`): `<source label>-<detector
  label> <wavelength>` for raw data, `<…> <dataTypeLabel>` for processed, like the recorder's C23
  channels; details: source, detector, data type, wavelength, label, `dataUnit` (the unit). A
  block whose list count differs from its columns gets `ch1…` names and a problem.
- `aux` signals that share one time vector become one `AUX` stream (CortiView's six IMU signals),
  others a stream each, named by their `name`.
- Each `stim` group's rows (onset, duration, amplitude) become `marker` events: label and text =
  the stim's name, number = the amplitude, the duration in the description.
- A time vector is either one time per sample or `[start, spacing]`; the sampling rate is the
  median spacing. `read` reads the stream's times and only the window's rows (all aux datasets of
  an `AUX` stream side by side), in slices; nothing is kept.

### Adding a format

When the recorder's output changes (e.g. to a binary file):

1. Write a `SessionReader` subclass in `src/recording_io/` that fills in the model above. Keep its
   format's names to itself: categories, labels, descriptions and spans are what the viewer uses.
2. Put it in `registry.READERS`, before the readers of older formats (keep those, for old
   recordings).
3. Test it like [tests/test_recording_io.py](../tests/test_recording_io.py): ideally a round trip
   of what the recorder writes.

The viewer needs no change. A format that can read a time window without loading everything can
do so in `read(stream_id, start, end)`; the viewer today asks for whole streams (sessions up to a
few hours fit in memory: a 2 h C23 recording with 121 channels is about 220 MB as float32).

## `src/viewer`: the app

| Module | What it does |
| --- | --- |
| [app.py](../src/viewer/app.py) | `run()`: log file `signal_viewer.log`, taskbar ID `SignalViewer.App`, the theme with the viewer's icon; `ViewerApp`: the start window, opening a session (`open_session`, wait cursor, messages via `dialogs`), one `SessionWindow` at a time, the state file `config/viewer_state.local.ini` |
| [start_window.py](../src/viewer/start_window.py) | `StartWindow`: Open recording… (Ctrl+O), drop a file, the recent list (`RecentRow`), its menu; only emits `open_requested` / `remove_requested` |
| [recent_sessions.py](../src/viewer/recent_sessions.py) | `RecentSessions`: up to 15 `RecentSession`s as JSON in the state file, one per session, with what the list shows (no reading of the drive to list them) |
| [selections.py](../src/viewer/selections.py) | the ticked signals per session (`folder|id`), the first view (`default_selection`: all, or the first 8 of a stream with more than 16 channels) |
| [session_window.py](../src/viewer/session_window.py) | `SessionWindow`: header, problems banner, `SignalTree` + `EventList`, toolbar, `ReviewPlotPanel` in a scroll area, `OverviewBar`; keeps the time window (`set_window`, `step`, `zoom`, `go_to`, `centre_on`, `show_whole`), keys, the Events switch and groups, remembered settings |
| [loader.py](../src/viewer/loader.py) | `StreamLoader`: one worker thread reading the streams in order through the reader; Qt signals `progress`, `loaded`, `failed`, `finished`; `stop()` before the reader is closed |
| [plot_panel.py](../src/viewer/plot_panel.py) | `ReviewPlotPanel`: the plots (below) |
| [overview.py](../src/viewer/overview.py) | `OverviewBar`: `envelope()` of one signal over the whole session, gaps and pauses, event ticks, the window as a `LinearRegionItem` |
| [event_list.py](../src/viewer/event_list.py) | `EventList`: the events of the groups shown; a click emits `event_activated(time)` |
| [time_axis.py](../src/viewer/time_axis.py) | `ElapsedAxisItem` (zero at the session's start), `tick_step` (1/2/5/10/15/30 s, 1/2/5/10/15/30 min, 1 h…), `format_elapsed` |

### Threads

Only the loader runs off the Qt thread: it calls `reader.read` and emits Qt signals, which Qt
queues to the window (the loader lives on the Qt thread). `SessionWindow.is_loading()` stays True
until the loader's `finished` is handled, so every `loaded`/`failed` before it has been handled.
Closing the window calls `loader.stop()`: the reader's `progress` callback raises after the chunk it
is reading, the thread ends, and only then is the reader closed.

### The plots ([plot_panel.py](../src/viewer/plot_panel.py))

`ReviewPlotPanel` works like the recorder's `SignalPlotPanel`, without its frame loop:

- `set_session(start, limits, signal_keys, units, unix_offset)`; `set_stream_data(stream_id, data,
  keys)` breaks the curves at gaps (`with_breaks`: a NaN row where `find_gaps` finds ≥ 5 sample
  periods and ≥ 0.5 s) and keeps the gaps for shading.
- Layout: Grid (`PLOT_HEIGHTS` by columns, four rows fit the screen with 1–2 columns) or Stacked (a
  plot per stream, lanes of 22–80 px); `PlotSlot`s until a plot comes into view (`visible_keys`,
  after scrolling or resizing); the layout follows the scroll area's height.
- `set_window(left, right)` sets every made plot's X range, the event lines inside the window and
  each plot's Y range at once, so a change paints once. Mouse wheel / drag on a plot: the ViewBox
  has `mouseEnabled(x=True, y=False)` and `xLimits` = the session; `sigRangeChangedManually` moves
  every plot and emits `window_changed` (not for ranges set by the program).
- Y: `YScaler` from scratch on each change (tidy, with headroom) over the samples in the window;
  per stream `auto` / `symmetric` / `fixed` (the range when chosen).
- Curves: 1 px pens, `connect="finite"`; `setClipToView` and peak `setDownsampling(auto=True)` **after**
  `PlotItem.addItem`, which resets both to the plot's defaults (without them every point is drawn:
  a window move with 121 stacked channels took 250 ms instead of 70 ms).
- Events: `set_events(events, spans)`, `set_event_groups(groups)`; lines (`marker_line` for markers
  and notes, `system_line` for labelled system events) only for the events inside the window, per
  made plot; shading = the stream's gaps + pauses (all plots) + its stalls and slow rates; the hover
  readout adds the event within `EVENT_HOVER_PX` of the pointer.

### Remembered (`config/viewer_state.local.ini`)

`recent_sessions` and `selections` (JSON texts), `open_folder`, `plot_view`, `plot_columns`,
`plot_grid`, `events_shown`, `events_markers`, `events_notes`, `events_system`, `window_s`, and the
session window's geometry.

## Tests

`tests/viewer/` (pytest-qt) with sessions written by
[tests/recordings.py](../tests/recordings.py)`:write_session` (CSV + manifest v1 by hand, no
recorder needed); `tests/test_recording_io.py` for the readers (a round trip through the real
`RecordingController`); `tests/ui_common/` for the shared parts; `tests/test_package_boundaries.py`
for the import rules.
