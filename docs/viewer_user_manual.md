# Signal Viewer — User Manual

## What this application does

Signal Viewer shows recordings made with Signal Recorder: every device's signals on one time
axis, with the markers, notes and the recorder's own events (pauses, stalls, reconnects) of the
session. It only reads recordings, it never changes them. It is a separate app with the same look
as the recorder; both can run at the same time.

It has two windows:

1. **The start window**: open a recording, or one of the recordings opened lately
2. **The session window**: the signals of one recording, its plots and its events

## Starting the application

- On a PC set up from the zip (see the README, "On another Windows PC"): double-click
  `run_viewer.bat` next to `run.bat`. The first start of either installs everything both need.
  You can also drop any file of a recording on `run_viewer.bat`: the viewer opens it straight away.
- From a development environment, in the project folder:

  ```bash
  python run_viewer.py
  python run_viewer.py "D:\data\CAS02\recording_20261028_112724_session.json"
  ```

The viewer has its own taskbar button and icon (the recorder's, with a magnifier). Its log is
`logs\signal_viewer.log`.

## The start window

- **Open recording…** (or Ctrl+O) asks for a file. A recording saved as an **XDF file** or an
  **HDF5 file** (`recording_<date>_<time>.xdf` / `.h5`, or the `.h5` renamed to `.snirf`) is that one file. For a recording saved as **CSV files**, pick
  **any** of its files: one of its CSV files, its session file (`…_session.json`), its markers
  file (`…_markers.csv`) or a device's calibration file. The viewer finds the session's other
  files itself: they all start with the same `recording_<date>_<time>_`. Other files in the
  folder (e.g. a `.snirf` export) are ignored.
- XDF files of other programs (e.g. LabRecorder's) open too: each stream is shown as a device,
  and marker streams as markers.
- **SNIRF files** (`.snirf`, e.g. CortiView's own recordings, or files saved by Homer3 or MNE)
  open too: the headset is the device (e.g. *c23 C2325062*), its light intensities are the stream
  *Intensity* with channels such as `S13-D9 760`, HbO/HbR (if the file has them) the stream *Hb*,
  the accelerometer and gyroscope the stream *AUX*, and each stim (marker) of the file is a marker
  named by its stim; the time axis starts at the measurement's start, the hover shows the time of
  day from the file.
  The file dialog starts in the folder you opened last.
- **Drop a file** of a recording anywhere on the window to open it.
- **Recent** lists the recordings opened lately, newest first: when it was recorded, its
  configuration, its length, its devices and its folder. Double-click or Enter opens one.
  Right-click: **Open**, **Open folder** (Explorer), **Remove from list**; Delete removes the
  selected one. A recording whose files are no longer there is greyed out with *Not found*;
  opening it offers to remove it from the list.

If a file is not part of a recording the viewer can read, a message says so and nothing opens.

## The session window

Opening a recording hides the start window; closing the session window brings it back. One
recording is open at a time: opening another replaces it.

The top shows the configuration's name, when it was recorded, its length, its devices and its
format. An amber banner lists anything missing or odd, for example:

- *There is no session file …*: the recording has only its CSV files; the viewer finds the
  devices and streams from the file names (sampling rates, units and the time of day are then
  unknown).
- *The recording was not stopped cleanly …*: the app or PC stopped during recording; everything
  written up to then is shown.
- *… its file … is missing* or *… can't be read*: that stream is left out, the others are shown.

### Reading the recording

All streams are read as soon as the window opens; a strip over the plots shows which one
(*Reading SpectrumC23Lsl › DATA (1 of 3)*) and how far. The plots fill in as each stream
arrives; until then a plot shows *reading…*. A 20-minute recording with a C23 and a Berry takes
about 3 seconds.

### Signals

The left panel lists the signals by device › stream › signal, with *N of M* counts, a filter, and
**All** / **None** (acting on the signals the filter shows). Tick a signal to plot it.

The first time you open a recording, every signal of a stream is ticked, except in a stream with
many channels (more than 16, e.g. the C23's 121): there only its first 8. After that the viewer
remembers what you ticked, per recording.

Right-click a signal or stream:

- **Show in overview**: draw this signal in the overview bar (see below).
- **Y scale** of its stream: **Auto** (each plot fits the samples in view), **Symmetric around
  zero**, or **Fixed at the current range** (stays when you move in time).

Ctrl+B (or the panel button at the top left of the plots) hides or shows the left panel.

### Plots

- **View**: **Grid** is a plot per signal in 1–4 **Columns**; **Stacked** is a plot per stream with
  each of its channels in its own lane, each scaled to fit its lane.
- **Time lines**: light vertical lines at round times.
- Each device has its own colour, its channels shades of it. Each plot names its signal at the top
  left. A grey band means the stream sent nothing there (a gap); the curve breaks across it.
- The time axis counts from the moment Start was pressed: `00:00`, `05:00`, `1:02:15`. Samples
  received just before Start have negative times (e.g. `-00:06`).
- **Hover** a plot: a line follows the mouse on every plot; the plot under the mouse shows the time
  from the start, the time of day and its value there, the others show their values (*–*: no sample
  near that time). Over an event's line it names the event, e.g. *· Note: subject moved*.

### Moving in time

The plots show one window of time. To choose it:

| Do this | To |
| --- | --- |
| Mouse wheel over a plot | zoom in or out around the mouse |
| Drag a plot left or right | move in time |
| **◀** / **▶**, or Left / Right | move by a quarter of the window |
| Page Up / Page Down | move by a whole window |
| Home / End | go to the start / end |
| + / − | zoom in / out around the middle |
| **Window** (seconds) | set the window's length (around its middle) |
| **Whole recording** | show everything |
| Click an event in the list | centre the window on it |

The keys work when the plots have the keyboard (click a plot first). Next to the arrows the window
is written out, e.g. *02:15 – 02:45 of 20:00*.

### The overview bar

Under the plots, the overview bar shows the **whole** recording: one signal's shape (by default the
first ticked one; change it with right-click › **Show in overview**), its gaps, the events as
short ticks along its top, and the pauses. The window you are looking at is the blue region:

- drag it to move in time;
- drag its left or right edge to make the window longer or shorter;
- click anywhere else on the bar to centre the window there.

### Events and notes

**Events** in the toolbar shows or hides them all; its **▾** menu chooses which:

- **Markers**: the marker buttons and keys pressed while recording, and markers sent by a device
  or another program: blue dashed lines with their number and name.
- **Notes**: blue dashed lines marked **N**; the note's text is in the hover and in the list.
- **Recorder events**: what the recorder noticed: the experiment's start and reconnect attempts as
  thin grey lines; pauses shaded amber on every plot; a stream that stopped sending (until it sent
  again) shaded grey and a stream sending too slowly shaded faint amber, on that stream's plots only.

The **Events** list under the signals shows the same events with their time and description
(*00:12.0 Note: subject moved*, *19:17.3 SpectrumC23Lsl › DATA back to its rate (244 %)*); its count
says how many are shown of all. Click one to centre the plots on it.

### What is remembered

Per recording: the ticked signals. For every recording: the view, columns, time lines, which
events are shown, the window's length, the window's size and position, the recent recordings and
the last folder. They are kept in `config\viewer_state.local.ini` (delete it to start afresh).

## Troubleshooting

- **"… is not part of a recording this app can read"**: the file is not an XDF, SNIRF or the
  recorder's HDF5 file, and its name
  does not start with `recording_<date>_<time>_` or no CSV or session file of that recording is in
  its folder.
- *The file ends in the middle of a chunk* / *A damaged part of the file was skipped*: an XDF file
  that was not closed (e.g. the recorder or the PC stopped) or is damaged; everything else in it
  is shown.
- **A stream is missing**: see the amber banner: its file is missing or can't be read (e.g. it was
  cut short by a full disk).
- **The time of day is missing in the hover**: the recording has no session file.
- **The viewer is slow with very many channels**: use Grid with fewer signals ticked, or Stacked
  (only the lanes on screen are drawn); a smaller window is faster than the whole recording.
- Anything else: `logs\signal_viewer.log`.
