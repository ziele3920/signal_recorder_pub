# Signal Recorder

A modular application for recording physiologic signals from multiple devices simultaneously, with a PyQt6 desktop GUI, dynamic device plugins, and real-time preview support.

## Quick start

The app runs on **Windows 10/11** with **Python 3.12** (64-bit). No device is needed to try it:
the shipped **Simulator** configuration replays a recorded Spectrum C23 session.

### 1. Install the dependencies

Either let `run.bat` do it (no Python needed, see step 2), or use your own Python 3.12, in the
project folder:

```bat
py -3.12 -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

Optional, for the automated tests: `pip install -r requirements-dev.txt`, then `python -m pytest`.

Only some devices need more: Bluetooth on the PC for the Muse S Athena and the Berry pulse
oximeter, the Data Translation Open Layers driver for the DT9800, and, for the Spectrum C23,
CortiView installed separately, sending its data over LSL (`SpectrumC23Lsl`) or its SDK REST API
(`SpectrumC23Sdk`).

### 2. Run the recorder

```bat
python run_gui.py
```

Or double-click **`run.bat`**. The first time, it downloads uv, Python 3.12 and the packages into
`.runtime\` inside the folder (internet needed, a few minutes, about 1 GB); later starts open the
app straight away. Keep the folder on a short path, e.g. `C:\signal_recorder\`.

Pick the **Simulator** configuration and click **Start**. Recordings are saved in `recordings\`.
The user guide is [docs/gui_user_manual.md](docs/gui_user_manual.md).

### 3. Run the viewer

```bat
python run_viewer.py
python run_viewer.py recordings\recording_<date>_<time>_session.json
```

Or double-click **`run_viewer.bat`**, or drop a recording's file on it. It opens CSV, XDF and HDF5
recordings and SNIRF files. The user guide is [docs/viewer_user_manual.md](docs/viewer_user_manual.md).

## System Architecture

The signal recorder follows a layered architecture:

![Architecture Diagram](docs/architecture.svg)

### Architecture Layers

1. **GUI Layer (PyQt6)**
   - Desktop application built with PyQt6, qasync and pyqtgraph, with its own dark theme
     (Graphite, `src/ui_common/theme.py`) and Lucide icons
   - Four-view workflow: configurations list, configuration editor, calibration, and recording
   - Uses a Qt signal bridge to receive backend state, progress, health, and preview events safely on the UI thread

2. **Orchestration Layer**
   - `RecordingOrchestrator`: high-level facade providing a simplified API for the GUI or scripts
   - Manages a 10-state system state machine: `IDLE`, `CONNECTING`, `CONNECTED`, `CALIBRATING`, `STARTING`, `RECORDING`, `PAUSED`, `STOPPING`, `DISCONNECTING`, `ERROR`
   - Coordinates controller startup/shutdown, calibration routing, pause/resume behavior, and error propagation
   - Undoes partial failures: if one device fails to connect or start, the others are
     disconnected or stopped again, so no device stays held; a failed calibration keeps the
     devices connected so it can be retried

3. **Controller Layer**
   - `DevicesController`: device registry with concurrent async lifecycle operations
   - `RecordingController`: CSV persistence with one daemon recording thread per reading device
   - `DeviceHealthMonitor`: background health surveillance based on sample-count progress
   - Automatic device connection restore triggered from health events
   - `PluginsManager`: dynamic device plugin discovery and loading from `devices.cfg`

4. **Device Plugin Layer**
   - `BaseDevice`: abstract device contract; each device exposes one or more named `DeviceStream`s
   - `DeviceStream`: a single named stream with its own queue, sample counter, channels and sampling rate
   - `SpectrumC23Lsl`: Cortivision Spectrum C23 via LSL (single `DATA` stream)
   - `SpectrumC23Sdk`: Cortivision Spectrum C23 via SDK REST API (single `DATA` stream)
   - `SpectrumC23Sim`: simulator that replays prerecorded CSV data (single `DATA` stream)
   - `MuseSAthena`: Muse S Athena via bundled OpenMuse utilities; exposes any of `EEG`, `ACCGYRO`, `OPTICS` streams from a single BLE connection
   - `DT9800`: Data Translation DT9800-series USB ADC via the Open Layers DataAcq API (ctypes); one user-defined stream per configured analog input
   - `BerryBM1000C`: Berry BM1000C pulse oximeter over Bluetooth LE (`bleak`, Berry protocol v1.5); `PPG` (pleth wave, infrared ADC sample) and `VITALS` (SpO2, pulse rate, RR interval, perfusion index, status, battery) streams at 1/50/100/200 Hz
   - `LslReader`: low-level LSL integration used by Spectrum C23 variants

## GUI Workflow

The desktop application is launched through [run_gui.py](run_gui.py) or directly with `python -m src.gui.app`.

The GUI is organized into four workflow views:

1. **Configurations view** (first screen)
   - Searchable list of configurations (presets) on the left with **Add configuration**, **Edit
     configuration**, a ⋯ menu (Edit, Duplicate, Delete, Open output folder) and **Start
     recording**; the selected one's last recording, output directory, experiment, device cards
     and markers on the right, read-only except each device card's switch, which leaves a device
     out of the next start (or uses one the configuration marks *not used*) without changing the
     configuration; kept per configuration until **Reset** or the app closes
   - Start checks the configuration (devices used, names, settings, experiment) before connecting

2. **Configuration editor**
   - Name, Save, Cancel (asks before discarding changes) and Delete; presets are saved in the
     gitignored `config/presets.local.json`, created on first run from the shipped
     `config/recording_presets.json`; an unreadable presets file is reported and never overwritten
   - Configure output directory and experiment; one card per device (on/off switch, name,
     streams, Configure, remove; **Add device** picks a type from a searchable list); markers
     with the keys that send them while recording; "● Unsaved changes" in the header
   - Configure each device via its card's **Configure** button — the popup contains the
     stream selection (one checkbox per stream, e.g. enable one, two, or all three of a
     Muse's `EEG`/`ACCGYRO`/`OPTICS`; all enabled by default) and the device-specific
     settings as typed form fields with their help (text/number fields, checkboxes, and
     searchable dropdowns for enumerated values such as the Muse `preset`), checked by the
     device as you type

3. **Calibration view**
   - One card per device: waiting, calibrating (with its time), passed, failed (with the reason) or no calibration needed
   - Retry calibration; a moving progress bar and elapsed time while calibrating
   - Review per-channel calibration results (signal level, quality pills, a bar of the good/moderate/bad counts and a channel map) for devices that report them
   - Proceed to recording only when all required devices are calibrated

4. **Recording view**
   - Show the recording state (pulsing REC), elapsed time, **Pause**/**Resume** and **Stop** (asks
     first) in the header bar, with one chip per device: data flowing, slow or reconnecting
     (attempt n), its battery (amber below 30 %, red below 15 %) and its measured rates on hover
   - Banners while a device is reconnecting (which attempt, since when) or the recording is paused
   - Display live preview plots with the signals as a device › stream tree (tick a device or
     stream, filter, All/None) in a collapsible side panel (Ctrl+B)
   - Stamp timeline events with numbered **markers** (tiles, or the keys 1–9) and free-text
     **notes** (N, then type and Enter; a note gets the time typing started), drawn as vertical
     dashed lines on every plot, listed under Recent, and saved to a per-session markers CSV
     (which also records pauses, stalls and reconnects automatically)
   - Each plot shows its signal's name and latest value (with its unit), one colour family per
     device, grey shading where data is missing, amber where paused, and on hover the time and
     every plot's value under the mouse; **View → Stacked** shows one plot per stream with its
     channels in lanes (as fNIRS/EEG viewers do)
   - Start the session's **experiment** (Session Settings, e.g. a CortiDesigner `start.bat`; none
     by default) once every recording device's samples are on the plots

For detailed GUI documentation:

- Developer-facing architecture: [docs/gui_architecture.md](docs/gui_architecture.md)
- End-user operating guide: [docs/gui_user_manual.md](docs/gui_user_manual.md)
- The Signal Viewer (a separate app for recordings): [docs/viewer_user_manual.md](docs/viewer_user_manual.md),
  [docs/viewer_architecture.md](docs/viewer_architecture.md)

## Threading Model

The system uses multiple threading patterns for responsive acquisition and persistence:

- **Recording threads**: one daemon thread per reading **stream** for queue consumption and CSV writing
- **Health monitor thread**: one shared daemon thread watching every stream's sample counter; a stream
  is stalled after its device's **health check interval** (a setting of each device, default 3 s) without
  samples — at least 3 sample periods for slow streams, and at least 10 s until its first sample — and
  reported slow when it delivers less than half its sampling rate
- **Main GUI thread**: Qt event loop with qasync integration for async orchestrator calls
- **Device worker processes**: each device runs in its own process; on Windows it is held in a
  Job Object together with every helper process it starts (e.g. the OpenMuse streamer), so they
  all end with the worker, also if the app crashes
  (see [docs/app_threading.md](docs/app_threading.md))

Thread safety is achieved through isolated per-stream queues and files, the standard-library thread-safe `Queue`, and atomic sample counting on each stream.

## Data Flow

Each device stream is recorded independently. A device with N enabled streams feeds N queues,
N recording threads and N CSV files.

### Persistence Path

```text
Stream reader -> stream.data_queue -> RecordingController thread -> CSV file (per stream)
                      |
                      -> stream.increment_sample_count()
                              |
                              -> DeviceHealthMonitor checks (per stream)
```

### Live Preview Path

```text
Stream reader -> stream.data_queue -> RecordingController preview batches (one float array per batch)
                                  -> RecordingOrchestrator callback (device_name, stream_name, rows)
                                  -> OrchestratorBridge Qt signal
                                  -> MainWindow / RecordingView / SignalPlotPanel
```

Live-preview signals are identified by the key `device_name:stream_name:signal_name`.

For display, `SignalPlotPanel` rebases each stream's timestamps to wall clock by classifying the
stream's clock domain (Unix `time.time()` vs LSL `local_clock()`), so plots from devices stamping
samples in different domains stay aligned on one time axis. This affects the preview only — CSV
files always receive the raw timestamps.

## Callback/Event System

The orchestrator exposes twelve callback types for GUI or script integration:

- `on_state_change(SystemState)` - system state transitions
- `on_error(str)` - error messages
- `on_progress(str, dict)` - progress updates and workflow details; each device's step of a
  fan-out comes with details `{"device", "step", "status"}` (`connect` / `calibrate` / `start` /
  `stop` / `disconnect`; `started`, `done`, `failed`), which the GUI's start/stop panel shows
- `on_device_stalled(str, str)` - a stream `(device_name, stream_name)` stopped producing samples
- `on_device_recovered(str, str)` - a stalled stream `(device_name, stream_name)` resumed
- `on_restore_failed(str)` / `on_restore_succeeded(str)` - a device's first failed / a successful reconnect
- `on_restore_attempt(str, int, str)` - `(device_name, attempt, outcome)` after each reconnect attempt
- `on_stream_rate(str, str, int, bool)` - `(device_name, stream_name, percent, low)` when a stream becomes slow or is back to its rate
- `on_preview_samples(str, str, list[list[float]])` - batched preview rows `(device_name, stream_name, rows)`
- `on_device_notice(str, str)` - `(device_name, message)`: something a device wants the user to know
  (`BaseDevice._notify_user`), passed on after connect, calibration, start and reconnect attempts,
  once per message and session
- `on_device_marker(str, str, float, int, str)` - `(device_name, stream_name, timestamp, number, name)`
  for each marker of a device's marker stream, once saved

## Automatic Connection Restore

When a stream stalls (its sample count stops increasing), the backend can try to restore the
device connection automatically. Restore acts on the whole **device** (a Muse has a single BLE
link, so all its streams recover together).

Flow summary:

1. `DeviceHealthMonitor` detects that a reading stream's sample counter has not changed for its
   device's health check interval (see the health monitor thread above).
2. `RecordingOrchestrator._handle_device_stalled(device_name, stream_name)` is called.
3. `RecordingOrchestrator` schedules `_restore_until_recovered(device_name)` on the asyncio loop.
4. That loop calls `DevicesController.attempt_device_restore(device_name)` for one mechanical
   reconnect attempt (`device.restore_connection()`, or worker recycle for isolated devices).
   If a soft restore reported success but no data came back (a driver stuck in a bad state),
   the next attempt restarts the device's worker process instead (`force_recycle`).
5. Success is decided by the health monitor, not by the reconnect call: the loop keeps retrying
   until the device's streams are reported healthy again (sample counts rising), then normal health
   checks emit `on_device_recovered`.

Notes:

- Restore is deduplicated per device: if several of a device's streams stall at once, only one
  restore flow runs until it completes.
- A mechanical reconnect reporting success does not end the loop — only health-monitor-confirmed
  recovery does. The loop also aborts if recording is no longer active.
- `BaseDevice.restore_connection()` is guarded by an in-progress flag/lock so overlapping restore attempts are skipped.
- Lifecycle calls on one device never overlap: every connect/calibrate/start/stop/disconnect and
  every restore attempt holds that device's lock (`DevicesController`).
- Stopping or disconnecting first cancels any restore in progress and waits for it to end, so a
  restore can't start a device again after **Stop**; no new restore is scheduled once recording
  has stopped.
- Automatic restore works without `set_callbacks()`; the callbacks only report it.
- The recording/preview path supports queue changes after reconnect by reading the current stream queue continuously.

## Core Components

1. **RecordingController** ([src/backend/recording_controller.py](src/backend/recording_controller.py))
   - Subscribes to the data queue of every stream across all reading devices
   - Manages one recording thread and one CSV file per `(device, stream)`
   - Writes timestamped CSV files with per-stream signal headers
   - Supports start, stop, pause, and resume of file persistence
   - Emits preview batches `(device_name, stream_name, rows)` even while persistence is paused
   - Writes rows every 100 samples or 1 s, so a crash loses at most about a second of data
   - Writes one per-session markers CSV: markers/notes via thread-safe `append_marker()`
     (exposed to the GUI through `RecordingOrchestrator.add_marker()`) and automatic events
     (pause/resume, stalls, reconnects) via `append_event()`
   - Writes one per-session manifest, `recording_<ts>_session.json` (see Output Format)

2. **DevicesController** ([src/backend/devices_controller.py](src/backend/devices_controller.py))
   - Manages multiple device instances
   - Provides async lifecycle methods for all devices: `connect()`, `disconnect()`, `calibrate()`, `start_reading()`, and `stop_reading()`
   - Runs connection, calibration, and reading operations concurrently across registered devices
   - Provides `attempt_device_restore(device_name)` for a single device-specific reconnect attempt (the orchestrator drives retries and confirms recovery via the health monitor)

3. **BaseDevice** ([src/plugins/devices/base_device.py](src/plugins/devices/base_device.py))
   - Abstract base class defining the device interface
   - All devices must implement async `connect()`, `disconnect()`, `calibrate()`, `start_data_reading()`, `stop_data_reading()`, `restore_connection()`, and sync `test_connection()`
   - Exposes one or more named `DeviceStream`s via `get_streams()`; each stream carries its own queue, sample counter, channels and sampling rate
   - Declares selectable streams via `AVAILABLE_STREAMS` / `available_streams()` so the GUI can offer per-stream selection without connecting
   - Says how the GUI presents it: `DESCRIPTION` (one line), `ICON` (a Lucide icon name in `src/ui_common/assets/icons`), `SIMULATOR` (no hardware needed)
   - Supports optional calibration via the `requires_calibration` flag

4. **MainWindow** ([src/gui/main_window.py](src/gui/main_window.py))
   - Owns the four-view workflow (configurations list → editor or calibration → recording;
     every session ends back on the list)
   - Builds an orchestrator from the selected preset
   - Loads device plugins dynamically
   - Routes calibration, preview ingestion, pause/resume, stop, and start-failure dialogs

## Device Calibration

Some devices require calibration before recording can begin.

### Calibration Workflow

1. A device sets `requires_calibration = True`
2. The device implements `calibrate()` with device-specific behavior
3. The GUI typically calls `connect_all(auto_calibrate=False)` so calibration can be handled explicitly in the calibration screen
4. The calibration view shows per-device results and enables recording only after all required devices succeed
5. Optionally, `calibrate()` sets `self._calibration_report` (`{"summary", "columns", "rows"}` plus an optional `"picture_svg"`, plain picklable values); the calibration view shows it as a per-channel table with the picture on its right (one tab per device)

Typical state transitions for a calibrated session are:

```text
IDLE -> CONNECTING -> CONNECTED -> CALIBRATING -> CONNECTED -> STARTING -> RECORDING
```

Devices that do not require calibration, such as `MuseSAthena`, skip the calibration workflow and transition directly from `CONNECTED` to `STARTING`.

When recording is paused, the state changes to `PAUSED`, but data acquisition and live preview continue while CSV writes are skipped.

## Device Simulator

`SpectrumC23Sim` allows running the full recording pipeline without a physical Spectrum C23 device or active LSL stream. It replays prerecorded data from a CSV file at a configurable sampling rate (default 35 Hz) and loops indefinitely. Samples are stamped with `pylsl.local_clock()`, so the simulator shares the same clock domain as LSL-based devices.

### Usage

```python
from src.plugins.devices.spectrum_c23 import SpectrumC23Sim

# Use the bundled simulation data
sim = SpectrumC23Sim()

# Or supply your own recording
sim = SpectrumC23Sim(csv_path="recordings/my_recording.csv", sampling_rate=10.0)
```

The simulator is registered in [src/plugins/devices/devices.cfg](src/plugins/devices/devices.cfg) and can be loaded by `PluginsManager` like any other device.

## Muse S Athena

`MuseSAthena` uses the bundled OpenMuse package to discover a Muse S Athena headset over BLE,
start a single OpenMuse subprocess that publishes one LSL outlet per enabled sensor, and feed each
sensor into the recording pipeline as its own `DeviceStream`.

Key behavior:

- any combination of the `EEG`, `ACCGYRO` and `OPTICS` streams from a **single** headset/BLE
  connection (default: all three); each is recorded to its own CSV at its own sampling rate
- one `MuseSAthena` row per physical headset — enable the streams you want via the row's
  **Configure** button (stream selection popup); a second row resolving to the same headset is
  refused when reading starts (an OS file lock per headset address, so it works across the
  per-device worker processes)
- optional `address` selection; if omitted, connection succeeds only when exactly one Muse headset is discovered
- optional `preset` selection passed through to OpenMuse (default: `p1041`; in the GUI this is
  a searchable dropdown offering `p20`, `p21`, `p50`, `p51`, `p60`, `p61`, `p1034`, `p1035`,
  `p1041`–`p1046`, `p4129`)
- no calibration required

### Usage

```python
from src.plugins.devices.muse_s_athena import MuseSAthena

# Record all three streams from the only discovered headset
muse = MuseSAthena()

# Or select specific streams and target a headset explicitly
muse = MuseSAthena(
   streams=["EEG", "OPTICS"],
   address="AA:BB:CC:DD:EE:FF",
   preset="p1041",
)
```

The plugin is registered in [src/plugins/devices/devices.cfg](src/plugins/devices/devices.cfg) and can be loaded by `PluginsManager` like any other device.

## Berry BM1000C pulse oximeter

`BerryBM1000C` records a Berry BM1000C pulse oximeter over Bluetooth LE with `bleak`, following
the Berry protocol v1.5 ([src/plugins/devices/berry_bm1000c/protocol.py](src/plugins/devices/berry_bm1000c/protocol.py)).
No pairing is needed; the PC's Bluetooth must be on and the oximeter must not be connected to
another program (e.g. a phone app).

- settings: `device` (empty = the closest oximeter found, by signal strength; or its address
  `00:A0:50:19:B2:2F`, the address's last digits `B22F`, or part of its Bluetooth name),
  `sampling_rate` (1, 50, 100 or 200 Hz, default 200), `adc_waveform` (`filtered` or
  `original` infrared ADC samples), `scan_timeout_s` (search time, default 10 s)
- streams, each optional: `PPG` (`pleth`, `ir_adc`) and `VITALS` (`spo2`, `spo2_real`,
  `pulse_rate`, `pulse_rate_real`, `rr_interval_ms`, `perfusion_index`,
  `perfusion_index_real`, `status`, `battery`), both at the packet rate; values the device marks
  as missing (SpO2 127, pulse rate 255, RR/perfusion/pleth 0) are written as `nan`
- timestamps come from the packet index (lost packets leave real gaps), anchored to
  `pylsl.local_clock()` with the shared `TimebaseReconstructor`; Bluetooth delivers in bursts
- two rows never use the same oximeter (an OS lock per address, `src/plugins/devices/address_lock.py`):
  with an empty `device`, the closest one not used by another row is taken
- the session file records the address, Bluetooth name, signal strength and the oximeter's
  software and hardware versions; on a stall the plugin reconnects to the same oximeter

## DT9800 ADC

`DT9800` records analog inputs from a Data Translation DT9800-series USB A/D converter
(verified with a DT9803). It calls the native **Open Layers** DataAcq API
(`oldaapi64.dll`) directly through ctypes ([src/plugins/devices/dt9800/oldaapi.py](src/plugins/devices/dt9800/oldaapi.py)),
so no compiled extension or extra Python package is needed.

Prerequisite: the Data Translation device driver / Open Layers runtime must be installed
(it ships with the DataAcq SDK installer) and the board must appear in the
**DT Device Collection Manager**. The board name shown there is what the optional
`board_name` setting matches; leave it empty to use the first board with an A/D subsystem.

Key behavior:

- streams are **user-defined**: each entry in the `channels` list becomes one `DeviceStream`
  (and one CSV) named after the channel; the plugin declares no static `AVAILABLE_STREAMS`
- per channel configuration: `input` (analog input number), `name`, `min_v`/`max_v`
  (expected input voltage range), `min_value`/`max_value` (engineering-unit rescale),
  `fs` (sampling rate in Hz)
- `[min_v, max_v]` selects the tightest ADC gain (from 1/2/4/8) that still covers the range;
  recorded values are rescaled linearly so `min_v` → `min_value` and `max_v` → `max_value`
- the board has a single hardware clock multiplexed across the channel list, so acquisition
  runs at the **highest** configured `fs` and slower channels are decimated by an integer
  factor (each channel's effective rate is snapped to `master_fs / round(master_fs / fs)`)
- timestamps are derived from the hardware sample clock (strictly monotonic, exact `1/fs`
  spacing), anchored to `pylsl.local_clock()` and slowly steered to track clock drift
- `channel_type` selects `single_ended` (default, up to 16 inputs) or `differential` (up to 8)
- active restore flow: on a stall (e.g. USB unplug/replug) the plugin tears down, reconnects
  and resumes acquisition
- no calibration required (the board is factory-calibrated)

### Usage

```python
from src.plugins.devices.dt9800 import DT9800

adc = DT9800(
    channels=[
        {"input": 8, "name": "CO2", "min_v": 0.0, "max_v": 5.0,
         "min_value": 0.0, "max_value": 500.0, "fs": 30.0},
        {"input": 9, "name": "EtCO2", "min_v": 0.0, "max_v": 5.0,
         "min_value": 0.0, "max_value": 500.0, "fs": 1.0},
    ],
)
```

A standalone hardware check (board discovery, capabilities, short acquisition) is available
without the GUI:

```bash
python -m src.plugins.devices.dt9800.smoke_test [--input 0] [--fs 100] [--seconds 2] [--board NAME]
```

The plugin is registered in [src/plugins/devices/devices.cfg](src/plugins/devices/devices.cfg) and can be loaded by `PluginsManager` like any other device.

## Requirements

- Python 3.12
- Install direct runtime dependencies with:

```bash
pip install -r requirements.txt
```

The current direct dependencies are:

- `pylsl`
- `requests`
- `pandas`
- `plotly`
- `PyQt6`
- `qasync`
- `pyqtgraph`
- `bleak`
- `mne-lsl`
- `numpy`
- `psutil`
- `h5py`

The `BerryBM1000C` plugin uses `bleak` (Bluetooth LE) and needs Bluetooth on the PC.

The `DT9800` plugin additionally requires the Data Translation Open Layers runtime
(installed system-wide by the DataAcq SDK / device driver installer); it has no extra
Python dependency.

## Running the Application

### On another Windows PC (double-click)

The other PC needs internet on the first start, nothing else (no Python, no git).

1. Here, on the development PC, double-click [make_package.bat](make_package.bat). It makes
   `dist\signal_recorder_<date>_<time>.zip` (about 25 MB) and shows it in Explorer
   ([tools/make_package.py](tools/make_package.py)): the project's files with your local changes,
   your configurations (`config/presets.local.json`), `local/experiments` and `package_version.txt` (the commit, saved in each recording's session file).
   No `.venv`, recordings or logs.
2. Copy the zip to the other PC and unzip it to a short path, e.g. `C:\signal_recorder_test\`.
3. Double-click `signal_recorder\run.bat` (or `run_viewer.bat` for the Signal Viewer, which uses
   the same setup). The first start downloads
   [uv](https://github.com/astral-sh/uv), Python 3.12 and the packages into `.runtime\` (a few
   minutes, about 1 GB); later starts open the app straight away. The console window shows the
   app's log; closing it closes the app.

To update: make a new zip, unzip it over the old folder (or to a new one; then copy your
`recordings\` and `config\presets.local.json` across) and double-click `run.bat`. It installs
packages again only when `requirements.txt` changed, and makes
its environment again when the folder was copied or moved. Nothing is installed outside the folder
except uv's download cache; delete the folder to remove everything. `run.bat` also works in a git
clone.

`run.bat` also puts the Visual C++ runtime's `msvcp140.dll` (from PyQt6) next to its Python, so the
Visual C++ Redistributable need not be installed: LSL needs it in processes without Qt, such as
the Muse stream. After installing, it asks Windows about every compiled file: Smart App Control
(Windows 11) or a company's Application Control policy may block files it does not know ("An
Application Control policy has blocked this file"). A package that has a pure-Python version (such
as zeroconf) is switched to it; anything else that is blocked
is listed in the console at every start: turn Smart App Control off (Windows Security > App &
browser control) or ask IT to allow the folder.

Still installed separately, only for the devices that need them: the Data Translation driver for
`DT9800`, Bluetooth for Muse and Berry, and CortiView for the Spectrum C23 (`SpectrumC23Lsl`,
`SpectrumC23Sdk`).

### From a development environment

GUI entrypoints:

```bash
python run_gui.py
```

or:

```bash
python -m src.gui.app
```

The Signal Viewer: `python run_viewer.py [file]` (see "Signal Viewer" below).

There is also a script-oriented example in [example_usage.py](example_usage.py).

## Running the tests

Install the test tools once, into the same environment as the app:

```bash
pip install -r requirements-dev.txt
```

Then, from the repository root:

```bash
python -m pytest                 # everything, about a minute
python -m pytest -m "not slow"   # skip tests that start device worker processes, ~15 s
python -m pytest tests/gui       # one folder or file
```

No hardware is needed: the tests use the `SpectrumC23Sim` simulator and a configurable test
double, [tests/fakes/fake_device.py](tests/fakes/fake_device.py), which can fail, stall or crash
on demand, also inside a worker process. GUI tests run Qt offscreen (pytest-qt). Tests marked
`xfail` describe known, still-open bugs (each names its item from the review list); when such a
bug is fixed, the test starts passing and pytest reports it, so the marker must be removed.

The suite covers device/stream names, plugin-declared settings, timestamp reconstruction,
CSV output (pause, markers, file collisions), health monitoring, the orchestrator state
machine with rollback and restore, process isolation (sample integrity, soft restore, crashed
worker recycle), the presets file, the live plot buffers, the configurations list and the
editor's Configure popups, and a full recording session through the main window.

## Device Lifecycle

Typical device lifecycle:

```text
Created
  -> await connect()
  -> await calibrate()            # if required
  -> await start_data_reading()
   -> await restore_connection()   # optional, when health monitor reports stall
  -> await stop_data_reading()
  -> await disconnect()
```

Note: all lifecycle methods defined by `BaseDevice` are asynchronous.

## Adding New Devices

To add a new device:

1. Create a new device class inheriting from `BaseDevice`
2. Declare the stream names the device can expose via `AVAILABLE_STREAMS` (single-stream devices
   declare one name, e.g. `("DATA",)`); devices whose streams depend on user configuration
   (e.g. `DT9800`, where each configured analog input is a stream) declare an empty tuple `()`
   and derive their streams from constructor kwargs instead. Also set `DESCRIPTION` (one line on
   what it records), `ICON` (the name of a Lucide icon shipped in `src/ui_common/assets/icons`; add the
   SVG there if needed) and, for a device that needs no hardware, `SIMULATOR = True`
3. Create a `DeviceStream` per enabled stream with `self._add_stream(name)` (typically in `__init__`),
   and populate each stream's channels/rate via `set_signals_info()` / `set_sampling_rate()` once known
4. Implement all required abstract methods:
   - `connect()`
   - `disconnect()`
   - `calibrate()`
   - `start_data_reading()`
   - `stop_data_reading()`
   - `restore_connection()`
   - `test_connection()`
5. Set `requires_calibration = True` if the device needs calibration
6. Declare the settings users can edit with `config_schema()` (one `ConfigField` per constructor
   kwarg, see [src/plugins/devices/config_schema.py](src/plugins/devices/config_schema.py)) and
   check them in `validate_config()`; the GUI's Configure popup is generated from these, so no
   GUI change is needed. Every device also gets the app's common settings
   ([src/backend/device_settings.py](src/backend/device_settings.py), e.g.
   `health_check_interval_s`); they are not passed to the constructor, so don't use those names. If a call can take longer than the defaults (connect 60 s,
   calibration 600 s, …), override `call_timeouts(config)`: a call that misses its deadline ends
   the device's worker process
7. Optionally override `get_device_info()` (extending `super()`) with the hardware facts known once
   connected, e.g. serial number or firmware; they are saved in each session manifest, together
   with the channel details given to `set_signals_info()`. A device that knows its battery level
   calls `self._set_battery(percent, charging=..., minutes_left=..., minutes_to_full=...)`
   whenever it learns it; the header bar shows it in the device's chip
8. Queue samples on each stream: one at a time as `{"timestamp": t, "data": [...]}` onto
   `stream.data_queue` plus `stream.increment_sample_count()`, or many at once with
   `stream.put_samples(timestamps, values)` (one `SampleBlock`, counted for you). Prefer blocks
   for fast devices — DT9800 queues one per hardware buffer and channel. A device that receives
   markers adds a marker stream (`self._add_stream("MARKERS", ["marker"], kind=DeviceStream.MARKERS)`)
   and queues `{"timestamp": t, "data": [number]}` per marker; the recorder writes them to the
   markers CSV and the GUI draws them like its marker buttons
9. Register the device directory and class name in [src/plugins/devices/devices.cfg](src/plugins/devices/devices.cfg)
10. Load it through `PluginsManager` or add it to GUI presets

## Output Format

Each configuration chooses how its recordings are stored (**Output format** in the configuration
editor): **CSV files** (the default, described below), one **XDF file**, or one **HDF5 file**.

### HDF5

Recorded as the XDF file below while the session runs (so a crash loses at most the last
second); when Stop is clicked, `recording_YYYYMMDD_HHMMSS.h5` is built from it (the stop panel
shows the progress), checked (every stream's samples, the events, the files) and the `.xdf` is
deleted. If building fails, the `.xdf` is kept and the app says so; build it later with
`python -m src.recording_io.hdf5 recording_YYYYMMDD_HHMMSS.xdf`. Layout
([src/recording_io/hdf5.py](src/recording_io/hdf5.py)):

| Path | Content |
| --- | --- |
| `/` attributes | `format` = `signal_recorder.hdf5`, `format_version` = 1, `writer`, `manifest` (the session manifest as JSON, see `recording_…_session.json` below) |
| `/streams/<device>/<stream>/time` | float64 (n): time stamps on the shared clock |
| `/streams/<device>/<stream>/values` | float32 (n, channels); the group's attributes: `channel_names`, `units`, `channel_details` (JSON), `sampling_rate_hz` |
| `/events/time`, `type`, `number`, `name` | the markers CSV's rows (number NaN when none) |
| `/files/<name>` | a calibration file's bytes (uint8) |

With **Add a SNIRF group (fNIRS)** (next to the HDF5 choice) the `.h5` is also a SNIRF 1.1 file
(https://github.com/fNIRS/snirf) for each fNIRS device that describes its probe (its `fnirs_probe`
device info): `/formatVersion`, `/nirs` (`/nirs1`, `/nirs2`… for several devices) with
`metaDataTags`, `probe` (wavelengths, source and detector positions),
`data1` (the light intensities, one `measurementList` per channel), `data2` (HbO/HbR, if recorded)
and a `stim` group per marker name; times in seconds from the recording's start. Homer3, MNE's
`read_raw_snirf` and NIRS Toolbox open it under a `.snirf` name (copy or rename it); the light
intensities are then in the file twice (`/streams` and `/nirs`).

Datasets are chunked and compressed (shuffle + gzip), readable by h5py, MATLAB (`h5read`), HDFView:

```python
import h5py
with h5py.File("recording_20261102_101500.h5") as h5:
    times = h5["streams/C23/DATA/time"][:]
    values = h5["streams/C23/DATA/values"][:]
    names = list(h5["streams/C23/DATA"].attrs["channel_names"])
```

### XDF

`recording_YYYYMMDD_HHMMSS.xdf` holds the whole session in Lab Streaming Layer's format (as
LabRecorder writes it; read with [pyxdf](https://github.com/xdf-modules/pyxdf), MATLAB
`load_xdf`, EEGLAB's XDF import or MNE via pyxdf):

- one stream per recorded stream, named `<device>:<stream>`: 32-bit values, 64-bit time stamps
  on the shared clock (the same clock as in the CSVs), channel labels with unit, type and
  wavelength where the device gives them
- `Events`: the markers CSV's rows (channels `type`, `number`, `name`)
- `Session`: the session manifest as JSON, once at start and completed at stop (as
  `recording_…_session.json` below)
- `Files`: the calibration files (name and base64 content), e.g. the C23's `…_calib.txt`

Written in chunks and handed to the OS at least every second, so after a crash everything but
the last second can be read (pyxdf reads such a file; it has no stream footers and only the
start's `Session` sample).

```python
import pyxdf
streams, _ = pyxdf.load_xdf("recording_20261102_101500.xdf", synchronize_clocks=False, dejitter_timestamps=False)
```

The Signal Viewer opens `.xdf` and `.h5` recordings (and other programs' XDF and SNIRF files, e.g.
CortiView's own `.snirf` recordings) like CSV recordings.

### CSV

Recorded data is saved as one CSV file **per stream** with the following structure:

- Filename: `recording_YYYYMMDD_HHMMSS_<device_name>_<stream_name>.csv`
- Columns: `timestamp`, `<channel_1>`, `<channel_2>`, ..., `<channel_n>`
- One row per sample written by the recording controller

Device and stream names are part of the file name, so they must not contain
`< > : " / \ | ? *` and must be unique ignoring case (Windows file names are case-insensitive);
see [src/naming.py](src/naming.py). Existing files are never overwritten: recording does not start
if a file already exists or two streams would map to the same file name.

A multi-stream device (e.g. a Muse recording `EEG`, `ACCGYRO` and `OPTICS`) produces one CSV per
enabled stream, each at that stream's own sampling rate.

Rows are written every 100 samples or every second, whichever comes first, so a crash loses at
most about a second of data.

Every session also writes a markers CSV (once per session, not per stream):

- Filename: `recording_YYYYMMDD_HHMMSS_markers.csv` (sharing the session's timestamp prefix)
- Columns: `timestamp`, `type`, `number`, `name`
- `marker` and `note` rows come from the marker tiles (or keys 1–9) and the note field
- automatic event rows record what happened to the session:

  | `type` | `number` | `name` | Written when |
  | --- | --- | --- | --- |
  | `device_marker` | marker number | the marker's name in the preset (else the number) | a device's marker stream delivered a marker, e.g. a headset's trigger input (also during a pause) |
  | `pause` / `resume` | 0 | | **Pause** / **Resume** is clicked (rows in between are not saved) |
  | `experiment_started` | 0 | the experiment's folder | the session's experiment was started (every device showed data, or after 15 s) |
  | `stalled` | 0 | `device/stream` | no new samples for the device's health check interval (at least 3 sample periods) |
  | `recovered` | 0 | `device/stream` | samples arrive again |
  | `rate_low` | percent of the rate | `device/stream` | the stream delivers less than half its sampling rate (over ≥ 10 s); no reconnect |
  | `rate_ok` | percent of the rate | `device/stream` | a slow stream is back to ≥ 80 % of its rate |
  | `reconnect` | attempt | `device: soft restore`, `device: worker restart` or `device: failed` | after each automatic reconnect attempt |
  | `reconnect_gave_up` | attempts | `device` | after the last attempt (only if a maximum is set) |

- `timestamp` is `pylsl.local_clock()` at that moment ([src/shared_clock.py](src/shared_clock.py)),
  the clock of the signal CSVs, so markers and events line up with the samples

A device's calibration may come with files of its own (the report's `files`), saved with each
recording started after it as `recording_YYYYMMDD_HHMMSS_<device>_<name>` (e.g. a device's
calibration result file).

And a session manifest, `recording_YYYYMMDD_HHMMSS_session.json`, with what the CSV files alone
don't say ([src/backend/session_manifest.py](src/backend/session_manifest.py)):

- the app version (git commit, `-dirty` with local changes), Python and OS, the preset name and,
  when devices were switched on or off on the configurations list for this run,
  `devices_switched_for_run` (device name -> used)
- per device: plugin, settings, hardware facts reported by the plugin (`get_device_info()`, e.g.
  serial number, board, resolution), the calibration table and the names of
  its saved calibration files (`calibration_files`)
- per stream: CSV file, sampling rate, channels with their details (units, wavelengths, gains)
  and, after stop, the number of rows written and the first/last timestamp
- `output_format`: `csv`, `xdf` or `hdf5`
- start and stop time, duration, total paused time, and `clock`: the shared clock and the wall
  clock read together, so CSV timestamps convert to wall-clock (Unix) time as
  `t - clock.at_start.shared + clock.at_start.unix`

It is written when recording starts and completed when it stops; `"stopped_at": null` means the
recording did not stop cleanly (e.g. the app crashed).

The `timestamp` column holds each sample's acquisition time on the shared clock
(`pylsl.local_clock()`), as every plugin must provide it (see
[docs/signal_synchronization.md](docs/signal_synchronization.md)), so CSVs of one session align
by direct comparison.

## Signal Viewer (reviewing recordings)

**Signal Viewer** is a separate app in this repository for looking at finished recordings, with the
recorder's look: open any file of a recording (or drop it on the window, or pick one of the recent
ones) and see every device's signals on one time axis counted from the start, in a grid of 1–4
columns or stacked lanes per stream, with the markers, notes, pauses, stalls and slow-rate stretches
of the session, a hover readout, mouse zoom and drag, and an overview bar of the whole recording.
It never changes a recording.

```bash
python run_viewer.py                      # the start window
python run_viewer.py <any file of a recording>
```

On a PC set up from the zip, double-click `run_viewer.bat` (or drop a recording's file on it).

- User guide: [docs/viewer_user_manual.md](docs/viewer_user_manual.md)
- Developers: [docs/viewer_architecture.md](docs/viewer_architecture.md) — the shared look
  (`src/ui_common`), the recording readers behind a format-neutral interface (`src/recording_io`:
  `open_session(path)`, one `SessionReader` per output format, so a new recorder format is one new
  reader) and the app (`src/viewer`).
