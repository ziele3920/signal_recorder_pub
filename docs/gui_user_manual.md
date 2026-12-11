# GUI User Manual

## What this application does

Signal Recorder lets you configure one or more devices, connect them, calibrate them when needed, record their signals to CSV files, and monitor incoming data in live preview plots.

The GUI has four screens:

1. Configurations: pick a configuration (a preset) and start recording with it
2. Configuration editor: add or edit a configuration
3. Calibration
4. Recording

## Starting the application

From the project root, start the GUI with either of these commands:

```bash
python run_gui.py
```

or:

```bash
python -m src.gui.app
```

The app has a dark look with its own window frame and taskbar icon (Signal Recorder, not
Python). The keyboard works everywhere: Tab moves between controls, and the control that has
the keyboard is outlined in blue. The window opens with the size and position you left it in.

Across the top of every screen, the **header bar** shows where you are (e.g. *Configurations ›
Edit configuration*) and the session state as a coloured label: Idle, Connecting, Calibrating,
Starting, ● Recording (red), ❚❚ Paused (amber), Stopping, Error. While recording it also shows
the elapsed time and one chip per device with its battery level.

Short confirmations (e.g. *Saved configuration*, *Recording started*) appear for a few seconds
in the bottom-right corner; hovering one keeps it. Messages from a device that you must not miss
(e.g. that a port it uses changed) stay there until you close them with ×; their text
can be selected and copied. Questions and errors open a window; its buttons say what they do
(e.g. **Delete**, **Keep editing**), and technical details, when there are any, are behind
**Show details**.

On first launch, the app creates your presets file, `config/presets.local.json`, as a copy of
the presets shipped with the app (`config/recording_presets.json`), or with a single `Simulator`
preset if there are none.

## Screen 1: Configurations

The app opens on the list of your configurations (presets).

- **Left:** a search field, the list, and below it **Add configuration**, **Edit
  configuration**, the **⋯** button and **Start recording**. Each configuration shows its name,
  a second line such as *2 devices · experiment bh* (the devices it uses, and its experiment's
  folder name) and the icons of its device types. Typing in the search field shows only the
  configurations whose name or device names contain the text. Edit, ⋯ and Start need a
  configuration selected in the list. The app remembers the last one you used and selects it at
  start; the keyboard is on the list, so the arrow keys choose one.
- **Right:** the selected configuration's details: its name and when it was last
  recorded (e.g. *Last recorded 18 Oct 2026, 14:02 · 12 min 40 s · 5 files*, *… not stopped
  cleanly …*, or *Not recorded yet*, from the session files in its output directory),
  **Open recordings** (opens the output directory), the output directory, the experiment (`None`
  if there is none), one card per device (its type's icon, name, type, and the streams it
  records; a device that is not used is dimmed and marked *not used*; hover a card for what the
  device type records) and the markers. Only the switch at the left of each device card can be
  changed here (see below).

**Using only some devices for a run.** Each device card has a switch: turn it off to start the
next recording without that device, or on to use a device the configuration marks *not used*.
The configuration itself is not changed: the card says *off for this run* / *on for this run*,
the heading says how many devices are used (e.g. *DEVICES · 1 OF 2 USED*) with *Switched for this
run · the configuration is not changed* and **Reset** (back to the configuration's choice), and
the list shows the configuration as *1 device this run*. The switches stay as you left them for
that configuration — through recordings and while you look at other configurations — until you
press **Reset** or close the app. The session file of each recording made this way lists them
under `devices_switched_for_run`. To change the configuration for good, use its **Use** switch
in the editor.

**Add configuration** and **Edit configuration** (or a double-click on a configuration) open the
configuration editor (Screen 2). **Start recording** (or Enter) starts a session with the selected
configuration (see "Starting a session"). The **⋯** button, or a right-click on a configuration,
offers **Edit**, **Duplicate** (saves a copy named *… (copy)* and selects it), **Delete** (after
you confirm) and **Open output folder** (a folder that doesn't exist yet is created by the first
recording). After **Stop**, a failed start, or **Back** on the calibration screen, you return to
this list with the configuration still selected.

## Screen 2: Configuration editor

The editor is where you name a configuration, set the output folder and experiment, and add or
edit devices and markers. It has three sections: the general settings at the top, **Devices**
below on the left and **Markers** on the right; the buttons are in a bar along the bottom that
stays in place when the page scrolls.

### Name, Save, Cancel and Delete

- **Name** at the top is the configuration's name. It must not be empty or the same as another
  configuration's name (ignoring upper/lower case). Changing it renames the configuration.
- As soon as something differs from the saved configuration, the header bar shows
  **● Unsaved changes** next to *Edit configuration* (it goes away if you change it back).
- **Save** stores the configuration and returns to the list with it selected.
- **Cancel** returns to the list. If you changed something, the app first asks "Save changes to
  '…'?": **Save** stores it, **Discard changes** throws the changes away, **Keep editing** (or
  Esc) keeps you in the editor.
- **Delete** (only when editing an existing configuration) deletes it after you confirm.

Your presets are saved in `config/presets.local.json`. This file belongs to this copy of the app
and is not part of git, so saving presets never shows up as a change there. The shipped
`config/recording_presets.json` is only the starting point and is never changed by the app; to
share your presets with others, copy them into that file yourself.

### Session settings

The session settings on this screen are:

- **Output directory**: where recordings will be written. Use **Browse** to pick a folder or
  type the path manually.
- **Output format**: how recordings are stored, explained next to the choice:
  - **CSV files** (the default): a CSV per stream plus the markers CSV, the session file and
    calibration files (see "Output files")
  - **XDF file**: one `recording_YYYYMMDD_HHMMSS.xdf` with everything in it — the streams, the
    markers and events, the session details and the calibration files — in Lab Streaming
    Layer's format, which pyxdf, MATLAB (`load_xdf`), EEGLAB and MNE read
  - **HDF5 file**: recorded as the XDF file while the session runs (nothing is lost if the PC
    stops); when you click **Stop**, one `recording_YYYYMMDD_HHMMSS.h5` is built from it (the stop
    panel shows *Building the HDF5 file… n %*; a long session takes a few seconds), checked, and
    the `.xdf` is deleted. If building fails you are told, and the `.xdf` is kept: run
    `python -m src.recording_io.hdf5 <the .xdf file>` to build the `.h5` later. HDF5 opens in
    h5py, MATLAB (`h5read`) and HDFView; the README describes its layout
  - **Add a SNIRF group (fNIRS)** (shown with HDF5 file, off by default): the `.h5` is also a SNIRF
    file for each fNIRS device that describes its probe (sources, detectors, positions) — light
    intensities, HbO/HbR if recorded, probe positions and markers — so Homer3, MNE
    (`read_raw_snirf`) and NIRS Toolbox can open it: copy or rename it to `….snirf` for them (the
    Signal Viewer opens either name). Devices without a probe (simulator, Berry, ADC) are only in
    the HDF5 part
- **Experiment**: the launcher of an experiment to run with the recording, e.g. the `start.bat`
  of a CortiDesigner experiment package. Use **Browse** to pick it; **None** (the default)
  means no experiment. It is saved with the preset. See "Running an experiment" below.

#### Running an experiment

When an experiment is set, it starts by itself once the recording runs and **every recording
device's samples are on the plots**, so no device is still starting when the subject begins.
If a device sends nothing for 15 s, the experiment starts anyway and a message names that
device.

- the launcher runs without a window, from its own folder, as if you had double-clicked it; a
  CortiDesigner experiment then opens in your browser. What it prints goes to
  `logs/signal_recorder.log` (e.g. the experiment's address); if it ends right away (e.g.
  Python is missing), an error popup shows its last lines
- the markers CSV gets an `experiment_started` row (name: the experiment's folder) at the
  moment it was started, and the session file records which experiment ran
- **Stop** does not end it, so you can still save its results in the browser. It is ended
  (with its local server) when you start the next recording or close Signal Recorder; the
  browser tab stays open and can be closed by hand
- **Start recording** (configurations list) is refused with "Experiment not found" if the file no
  longer exists
- markers a device delivers on a marker stream are saved as `device_marker` rows and drawn on
  the plots. To give the experiment's marker codes names, add them to the **Markers** section (a
  CortiDesigner package lists its codes and labels in `marker_manifest.json`)

### Devices

Each device is a card, from left to right:

- an on/off **switch**: use this device in the next session or not (a device that is off is
  dimmed and kept in the configuration)
- the icon of its device type
- its **name** (click it to edit): the label used in output filenames and signal naming. Each
  enabled device needs its own name (ignoring upper/lower case, so `Muse` and `muse` count as
  the same), and a name must not contain `< > : " / \ | ? *`. Under it, the device type (the
  plugin); hover the type to read what it records
- the **streams** it will record, as chips (hover them to see the device's current settings)
- **Configure**: opens the device's settings popup
- the bin: removes the device from the configuration (Cancel without saving brings it back)

The section's title counts the devices (e.g. *DEVICES · 3*).

#### The Configure popup

Click **Configure** on a device card to open a popup window with up to three sections:

- **Streams to record**: one checkbox per stream the device can record. Tick the streams you
  want (at least one, else the popup shows "Tick at least one stream to record"). A single-stream device (e.g. Spectrum) shows one stream; a Muse shows `EEG`,
  `ACCGYRO`, `OPTICS`. By default all streams are enabled, so you only need to narrow the
  selection. Each enabled stream is written to its own CSV at its own sampling rate.
- **Channels / Streams** (DT9800 only): a table where you define the analog inputs to record —
  one row per input, and each row becomes one recorded stream/CSV. Use **Add channel** and
  **Remove selected** to manage rows; the columns are described in the DT9800 section below.
- **Settings**: one labelled field per device setting, with a short explanation under it. Text
  settings show a text field, numbers show a numeric field (shown without trailing zeros, e.g.
  `10`), and on/off settings show a checkbox. Settings with a list of known values show a
  dropdown — you can type part of a name to filter the list (e.g. typing `104` in the Muse
  `preset` dropdown narrows it to the `p104x` presets). The last field,
  **Health check interval [s]**, exists for every device (default 3 s): if a stream of this
  device sends no samples for this long while recording, it is reported stalled and the device
  is reconnected automatically. Raise it for a device that pauses its data now and then (e.g. a
  slow or bursty stream), lower it to notice dropouts sooner. Streams slower than one sample
  per second always get at least three sample periods, and each stream gets at least 10 s for
  its first sample.

The device checks its settings while you type: if something is wrong (e.g. both Spectrum signal
filters off, an invalid DT9800 channel row, a missing template file, no stream ticked), a red
box above the buttons lists the problems and **OK** stays disabled until they are fixed. Press
**OK** to apply or **Cancel** to discard your changes.

The same check runs when you press **Start recording** in the configurations list, also for rows
whose popup you never opened: an **Invalid device settings** warning names the device row and its
problems.

### Markers

Beside the devices is a **Markers** section that defines the marker buttons available on the
recording screen. Each marker shows its **number** (fixed), its **name** (click it to edit; an
empty name means the number) and, for markers 1–9, the key that sends it during recording
(the key is the marker's number):

- **Add** appends a marker, numbered after the highest existing number
- the × of a marker removes it
- **Reset** restores the five default markers (numbered `1`–`5`)

Markers are saved with the preset, so each preset keeps its own marker set. During recording,
each marker becomes a button. (Free-text notes are always available via the
recording screen's note field (**N**) and do not need to be configured here.)

### Adding a device

1. Click **Add device**
2. In the list of device types, each shows what it records and whether it needs hardware or is
   a **simulator**. Type to search (name or description; the arrow keys move through the
   list), then double-click a type, or press Enter, or click **Add**
3. A new card is added with default settings, named after the device type; if a device already
   uses that name, `-2`, `-3`, … is appended (e.g. a second Muse is named `MuseSAthena-2`)

### Removing a device

Click the bin on its card.

### Editing device settings

You can edit the device name directly on its card. The name rules above are checked when you
press **Start recording** in the configurations list.

Device-specific settings are edited in the **Configure** popup, under **Settings**. The
available settings per device:

#### Simulator (`SpectrumC23Sim`)

- `sampling_rate` (number, default `35.0`)
- `read_raw_signals` (checkbox, default on)
- `read_haemo_signals` (checkbox, default on)

#### LSL (`SpectrumC23Lsl`)

- `read_raw_signals` (checkbox, default on)
- `read_haemo_signals` (checkbox, default on)

#### SDK (`SpectrumC23Sdk`)

- `api_host` (text, default `localhost`)
- `api_port` (number, default `9600`)
- `template_path` (text, default
  `./assets/plugins/devices/spectrum_c23/example_template_new.template`)
- `calibration_timeout` (number, default `120`)
- `read_raw_signals` (checkbox, default on)
- `read_haemo_signals` (checkbox, default on)

#### Muse S Athena (`MuseSAthena`)

- `address` (text, default empty)
- `preset` (searchable dropdown, default `p1041`; available: `p20`, `p21`, `p50`, `p51`,
  `p60`, `p61`, `p1034`, `p1035`, `p1041`, `p1042`, `p1043`, `p1044`, `p1045`, `p1046`,
  `p4129` — type part of a name to filter the list)

Muse S Athena notes:

- choose which streams to record (`EEG`, `ACCGYRO`, `OPTICS`) using the popup's
  **Streams to record** checkboxes
- one `MuseSAthena` row per physical headset records every ticked stream over a single BLE
  connection; each stream is written to its own CSV at its own sampling rate
- leave `address` empty only when exactly one Muse headset is powered on and discoverable
- the headset's Bluetooth link is released whenever its device process ends, also if the app
  crashes, so it can be reconnected right away
- Muse S Athena does not require calibration

#### DT9800 ADC (`DT9800`)

- `board_name` (text, default empty — uses the first Data Translation board found; set it to
  the name shown in the DT Device Collection Manager, e.g. `DT9803(00)`, to pick a specific
  board)
- `channel_type` (dropdown: `single_ended` — default, up to 16 inputs — or `differential`,
  up to 8 inputs)

The recorded inputs are defined in the popup's **Channels / Streams** table. Each row is one
analog input and produces one stream/CSV:

- **Input #**: the analog input number on the board (0-based)
- **Name**: the stream name, used in filenames, signal labels and the CSV header
- **Min V** / **Max V**: the voltage range you expect on this input; the plugin picks the
  tightest matching ADC gain, so a narrower range gives better resolution
- **Min value** / **Max value**: the engineering-unit values written to the CSV — the measured
  voltage is rescaled linearly so `Min V` maps to `Min value` and `Max V` to `Max value` (use
  the same numbers as Min V/Max V to record plain volts)
- **fs [Hz]**: the sampling rate for this channel

DT9800 notes:

- the board has one hardware clock, so it samples at the **highest** configured `fs`; slower
  channels keep every Nth sample, and rates that do not divide evenly are snapped to the
  nearest achievable value
- channel names (ignoring upper/lower case) and input numbers must be unique, names must not
  contain `< > : " / \ | ? *` (each name is part of a CSV file name), `Max V` must be greater
  than `Min V`, and `fs` must be positive — the popup rejects invalid rows when you press **OK**
- requires the Data Translation device driver / Open Layers runtime to be installed and the
  board to be visible in the DT Device Collection Manager
- DT9800 does not require calibration

#### Berry BM1000C pulse oximeter (`BerryBM1000C`)

Records a Berry BM1000C pulse oximeter over Bluetooth. Switch it on, keep it near this PC, and
make sure no other program (e.g. a phone app) is connected to it. No pairing is needed.

- **Device (address, last digits or name)** (text, default empty): which oximeter. Empty = the
  closest one found (strongest signal). Otherwise its Bluetooth address
  (`00:A0:50:19:B2:2F`), the address's last digits (`B22F`, often on the label) or part of
  its Bluetooth name
- **Sampling rate [Hz]** (number, default `200`): `1`, `50`, `100` or `200` packets per second
- `adc_waveform` (dropdown: `filtered` — default — or `original`): which infrared signal the
  oximeter sends in `ir_adc`
- **Search time [s]** (number, default `10`): how long to look for oximeters when connecting

Streams (tick them in **Streams to record**):

- `PPG`: `pleth` (the pleth wave, 1–100) and `ir_adc` (the infrared light sample)
- `VITALS`: `spo2` and `spo2_real` (%), `pulse_rate` and `pulse_rate_real` (bpm),
  `rr_interval_ms`, `perfusion_index` and `perfusion_index_real` (‰), `status` (1 sensor off,
  2 no finger, 4 no pulse signal, 8 pulse beat; added up) and `battery` (%). The plain values
  are averaged, the `_real` ones real-time

Berry notes:

- both streams have one row per packet, at the sampling rate. A value the oximeter doesn't
  have yet (e.g. SpO2 before it found the pulse) is written as `nan` and left out of the plots
- packets lost over Bluetooth leave a gap in the timestamps instead of being glued together
- two Berry rows never take the same oximeter: with empty **Device**, the second row takes the
  next closest one. The session file records each oximeter's address, name, signal strength
  and software/hardware versions
- if the oximeter is switched off or goes out of range, the app reconnects to the same one when
  it is back
- its battery level is shown in its chip in the header bar while recording
- no calibration is needed

### Important rule for Spectrum devices

For these plugins:

- `SpectrumC23Lsl`
- `SpectrumC23Sdk`
- `SpectrumC23Sim`

at least one of the `read_raw_signals` and `read_haemo_signals` checkboxes must be ticked.

If both are unticked, the Configure popup refuses **OK**, and recording cannot start.

## Starting a session

To begin, select the configuration in the list (Screen 1) and click **Start recording**. Before
anything connects, the app checks the configuration: at least one device must be used, device
names must be valid and different, each device's settings must be valid, and the experiment
(if any) must exist. If not, a message says what to fix in the editor.

While startup is running, a panel over the window lists every device of the configuration
with what it is doing (*Waiting*, *Connecting…*, *Connected*, *Starting…*, *Started*, or in
red e.g. *Could not connect*), a spinner, tick or cross, and how long it has taken so far, so a
slow device is easy to spot. The window underneath takes no clicks until the panel closes. Its
**Cancel** button (or Esc) stops the startup at once, even while a device is still searching
(e.g. a Bluetooth search of several seconds), and disconnects the devices. The same
panel, without Cancel, shows the devices stopping and disconnecting after **Stop**, after
**Back** on the calibration screen, and when you close the app.

Each device has a time limit per step (connecting, calibrating, …), set by the device type and
its settings (e.g. `SpectrumC23Sdk` adds its `calibration_timeout`). A device that doesn't
finish a step in time is stopped and reported, e.g. "connect timed out after 60 s".

## Screen 3: Calibration

If one or more enabled devices require calibration, the app opens the calibration screen instead of starting recording immediately.

Devices that do not require calibration, including `MuseSAthena`, skip this screen unless another enabled device still needs calibration.

The screen shows:

- one card per device of the session: *Waiting*, then while it calibrates a spinner and its
  time (*Calibrating · 0:42*), then **Passed** (green tick, *took 1:12*) or **Failed** (red,
  with the reason the device gave); devices that need no calibration
  show *Ready · No calibration needed*
- while calibrating: a moving progress bar and the seconds elapsed, so you can see it is still
  working (a Spectrum C23 calibration usually takes 10–60 s)
- **Channel results**, for devices that report them: one tab per
  device with
  - a summary line with the number of channels and how many are `good`, `moderate` and
    `bad` (and `overexposed`, if any); they add up to the rows of the table
  - a bar split by those numbers (green, amber, red, white — white for overexposed, as in
    CortiView) with their counts under it
  - a table with one row per channel and wavelength (e.g. `S1-D1 760nm`): the LED power
    (`DC`), `PWM`, the measured `Signal` and `Raw` levels and the **Quality** as a coloured
    label with an icon (✓ good, ⚠ moderate, ✗ bad, ⓘ overexposed)
- on the right, in its own panel over the full height of the window, a channel map of the
  device selected in the tabs, for devices that provide one
- a **Back** button that disconnects the devices and returns to the configurations list
  (not available while a calibration is running; wait for it to finish)
- a **Retry calibration** button
- a **Start recording** button that stays disabled until all required devices succeed

Check the channel results before starting: if important channels are `bad` or `overexposed`,
adjust the optodes on the head and click **Retry calibration**.

### If calibration fails

1. read the **Calibration failed** dialog. After **OK** you stay on the calibration screen: the
   failed device's card (with its reason) and the channel report show what went wrong, and
   the devices stay connected
2. correct the device problem (e.g. adjust the optodes)
3. click **Retry calibration**, or **Back** to disconnect the devices and change the
   configuration

When all required devices show **Passed**, **Start recording** becomes available.

## Screen 4: Recording

After a successful start, the app switches to the recording screen.

This screen shows:

- in the header bar: the state, the elapsed time, **Pause**/**Resume** and **Stop**, and one chip
  per device with its health and battery
- a banner above the plots while a device is reconnecting or the recording is paused
- on the left (hide or show it with the panel button above the plots, or **Ctrl+B**; the app
  remembers your choice): the signals, the marker tiles, the note field and the recent markers
- the plot settings and the live preview plots

### Header bar while recording

The header bar shows **● REC** (red, slowly pulsing; **❚❚ Paused** in amber while paused), the
elapsed time (`hh:mm:ss`), **Pause** (it becomes a blue **Resume** while paused) and **Stop**.

Each device has a chip:

- a green dot while its data flows; amber with e.g. *slow 45 %* (or *PPG slow 45 %* for a device
  with several streams) when a stream delivers less than half its sampling rate (a message in
  the corner says so too; nothing is reconnected, the data still flows); red with
  *reconnecting · attempt 2* while it is being reconnected
- its **battery level** with a battery icon, e.g. `C23 87 %` (updated every second; a lightning
  icon while charging). Below 30 % the level turns amber, below 15 % red. Devices that report a
  battery: `BerryBM1000C` (every packet)
- hover over a chip for each stream's measured rate (e.g. *PPG: 199 Hz of 200 Hz*) and the
  battery details: whether it is charging and, if the device says, how long it will still run
  (or how long until it is full)

### Plot settings

Above the plots:

- **Window** (seconds shown), **fps** (frames per second: 10, 20 or 30; 10 by default — more is
  smoother and uses more CPU), **View** (*Grid* or *Stacked*, see below), **Columns** (1–4, for
  the Grid view) and **Time lines** (light vertical lines at whole seconds); the app remembers
  fps, View and Time lines
- the panel button on the left hides or shows the left column
- right-click a stream (or a device) in the signals for its **Y scale**: *Auto* (the default),
  *Symmetric around zero*, or *Fixed at the current range*

### Signals

The left column lists the signals as a tree: device › stream › signal, with how many are shown
(e.g. *12 of 16*).

You can:

- tick or untick a signal, a whole stream or a whole device (a device or stream that is partly
  shown has a partly filled box)
- use **All** / **None**
- type in the **filter** field to show only signals whose name (or stream or device name)
  contains the typed text — clearing the field shows all signals again

When a filter is active, **All** and **None** apply only to the signals currently listed.
Only ticked signals are shown in the live plots.

### Markers and notes

Below the signals are tiles for stamping events onto the recording timeline:

- each configured marker has a tile with its number, name and key: click it, or press the key
  (markers 1–9: the keys **1**–**9**), to stamp that numbered marker immediately; the tile
  flashes and a dashed line labelled with its number is drawn on every plot
- **Note** (or the key **N**) puts the cursor in the note field: type the note and press
  **Enter**. The note gets the time you **started typing** it, and a dashed line labelled `N` is
  drawn. **Esc** discards it. While you type a note, the number keys type into the note
- **Recent** lists the latest markers with their times, newest first: yours, notes, markers from
  devices (with the device's name) and when the experiment started

Markers and notes are saved to a separate per-session CSV (see Output files). The marker tiles
are defined per configuration in the editor (see the **Markers** section there).

### Live preview plots

The plots display recent data for the selected signals.

Important behavior:

- plots are for monitoring, not exploration
- mouse zoom and pan are intentionally disabled
- each plot shows its signal's name, device and stream at the top left, and the latest value
  with its unit (when the device gives one, e.g. *%* or *V*) at the top right, renewed 4 times a
  second; *–* means the device sends no value right now (e.g. the oximeter without a finger)
- each device has its own colour family (e.g. the C23 in cyan, the Berry in coral), its channels
  in lighter and darker shades of it
- **hover** over a plot: a thin line marks that moment on every plot on screen, each shows its
  value at that moment, and the plot under the mouse shows the time (HH:MM:SS.s); move the mouse
  away to see the latest values again
- the visible time span is controlled by **Window**, the smoothness by **fps**
- **Columns** changes how many plot columns are shown, from 1 to 4 (Grid view)
- **View → Stacked** shows one plot per stream with its channels one under the other, each in
  its own lane, scaled to fill it, its name on the left, and one time axis at the bottom — the
  usual way to watch many fNIRS/EEG channels at once. The lanes are as high as the screen allows
  (at least 22 px; scroll for more). Hover a lane for its name, value and the time at the top
  right of its plot. Y scale, markers, gaps and pauses work as in the grid; **Grid** goes back
- all plots show the same moment: the window ends 0.3 s before now and scrolls smoothly, so
  samples that arrive in batches never make the view jump
- the time axis shows the wall-clock time; signals from different devices are aligned to this
  common clock for display even when their sources stamp samples in different clock domains
  (the recorded CSV files keep the original device timestamps)
- a curve may end slightly before the right edge of its plot — that is the device's real
  delivery latency (e.g. Bluetooth buffering), not a display problem
- **Y** follows the signal calmly: it grows at once when the signal leaves the range and
  shrinks slowly when it gets smaller, to tidy values (see Y scale above)
- only the plots you can see are drawn: with many channels (e.g. a 300-channel C23) the ones
  further down are made and drawn when you scroll to them, so the screen stays light
- markers appear as dashed blue lines with their number at their real time, when the window
  reaches it
- **grey shading** is time without data: the curve breaks where a stream sent nothing for a
  while (5 sample periods, at least 0.5 s), and a stalled stream is shaded from its last sample
  until it sends again; **amber shading** is a pause (nothing was saved then)

### Automatic recovery during recording

If a stream stops delivering samples while recording is active, the backend can attempt to restore
that device's connection automatically. Restore acts on the whole device (a Muse has one BLE link,
so all its streams recover together) and runs once even if several streams stall at the same time.

What you should expect:

- A banner above the plots says which device is reconnecting, which attempt it is and since
  when its data is missing (e.g. *Reconnecting Berry (attempt 2, no data since 14:03:12). The
  other devices keep recording.*); its chip in the header turns red.
- The backend may retry restore attempts (plugin-dependent).
- When recovery succeeds, the banner goes away and a message says that the device sends data
  again.
- Live preview and file writing resume automatically when samples start flowing again.

Current restore implementation status:

- `MuseSAthena`: active restore flow (disconnect, reconnect, restart stream reading)
- `DT9800`: active restore flow (stop acquisition, release the board, reconnect, resume)
- `SpectrumC23Lsl`: placeholder restore method
- `SpectrumC23Sdk`: placeholder restore method
- `SpectrumC23Sim`: placeholder restore method

### Pause and resume

Click **Pause** (header) to pause writing samples to CSV files.

While paused:

- device acquisition continues
- live preview continues
- plots are visually dimmed
- the state shows **❚❚ Paused** and an amber banner says *Paused: nothing is saved*

Click **Resume** (header or banner) to continue writing samples to disk.

### Stop

Click **Stop** (header) to end recording. The app asks first ("Stop recording? The files are
closed and the devices disconnect."); **Stop** (red) confirms, **Cancel** or Enter keeps
recording.

Stopping the session:

- stops recording
- triggers device shutdown through the backend workflow
- returns you to the configurations list when the stop sequence completes

## Output files

With **Output format** XDF file or HDF5 file, the whole session is one file,
`recording_YYYYMMDD_HHMMSS.xdf` or `recording_YYYYMMDD_HHMMSS.h5`, holding the same data, events, session details and calibration files as the CSV files described
below (the configurations list shows the output format of each configuration, and its last
recording in either format; the Signal Viewer opens both). The rest of this
section describes the CSV files.

Each active **stream** writes its own CSV file. A device with several enabled streams produces one
CSV per stream.

Filename format:

```text
recording_YYYYMMDD_HHMMSS_<device_name>_<stream_name>.csv
```

Each CSV contains:

- a `timestamp` column
- one column per signal emitted by that stream

Existing files are never overwritten: if a file name is already taken, or two streams would end
up with the same file name (e.g. device `A_B` with stream `C` and device `A` with stream `B_C`),
recording does not start and an error names the file.

Rows reach the files at least every second, so if the computer or the app crashes, at most
about the last second is lost.

Two more files are written for the whole session (not per stream):

```text
recording_YYYYMMDD_HHMMSS_markers.csv
recording_YYYYMMDD_HHMMSS_session.json
```

and a device's calibration result, when the device provides one (the Spectrum C23 does):

```text
recording_YYYYMMDD_HHMMSS_<device>_calib.txt
```

The **markers CSV** has the columns `timestamp`, `type`, `number` and `name`. Besides your
markers (`marker`) and notes (`note`), it holds the markers devices deliver (`device_marker`, e.g.
a headset's trigger input; `number` is the marker number,
`name` the name of that marker button) and records automatically what happened during the session:

- `pause` and `resume` when you click **Pause** and **Resume** (rows in between are not saved)
- `experiment_started` when the session's experiment was started (name: its folder)
- `stalled` when a stream has sent no data for its device's **Health check interval** and
  `recovered` when its data comes back; `name` is `device/stream`
- `rate_low` when a stream delivers less than half its sampling rate and `rate_ok` when it is
  back to normal; `number` is the percentage of the sampling rate. The device is not
  reconnected for this, the data keeps being recorded
- `reconnect` after each automatic reconnect attempt (`number` is the attempt, `name` says how it
  went, e.g. `Muse: soft restore`), and `reconnect_gave_up` if the app stops trying

The timestamp matches the clock of the signal CSVs, so markers and events line up with the
signals in post-processing.

The **session file** (JSON) describes the recording: app version, preset, each device's settings,
serial number and other hardware facts the device reports, its calibration result (and the names
of its saved calibration files), each stream's
sampling rate and channel details (units, wavelengths, gains), and how many rows were written. It
also holds a pair of clock readings to convert the CSV timestamps to date and time. It is created
when recording starts and completed at Stop; if it still says `"stopped_at": null`, the
recording did not end normally.

## Troubleshooting

### Problems in the Configure popup

Symptom:

- the **Configure** popup shows a red box of problems and **OK** is disabled

What to do:

- fix the settings named in the box; it updates as you type and **OK** works again once it is
  gone. It lists either a value that could not be read (e.g. text in a numeric DT9800 cell) or
  the device's own rules (see the device sections above)

### Invalid device settings at start

Symptom:

- startup is blocked with an **Invalid device settings** warning naming a device row

What to do:

- open that row's **Configure** popup, fix the listed settings and press **OK**. This happens
  for presets edited by hand or saved by an older version (e.g. a setting stored as text
  instead of on/off)

### Presets file can't be read

Symptom:

- at start-up an error says the presets file `config/presets.local.json` can't be read; the
  configurations list shows the shipped presets, and **Save** / **Delete** in the editor show
  **Configuration not saved** / **Configuration not deleted**

What to do:

- the file was left exactly as it was, so nothing is lost. Open it in a text editor and fix it
  (often an editing typo, or leftover `<<<<<<<` / `>>>>>>>` lines from a merge), then restart the
  app. To start again from the shipped presets instead, rename or delete the file and restart
- if only some presets are missing, the error names them: those entries can't be read, are not
  shown, and are kept in the file until you fix them

### No enabled device

Symptom:

- the app warns that at least one device must be enabled

What to do:

- edit the configuration and switch on at least one device

### Invalid or duplicate device name

Symptom:

- startup is blocked with an **Invalid device name** or **Duplicate device name** warning

What to do:

- rename the device rows named in the warning: every enabled device needs its own name
  (`Muse` and `muse` count as the same), without any of `< > : " / \ | ? *`

### Same Muse headset in two rows

Symptom:

- recording does not start and the log says another MuseSAthena instance is already using the
  headset

What to do:

- keep one `MuseSAthena` row per physical headset; to record two headsets, set each row's
  `address`

### Both Spectrum signal filters disabled

Symptom:

- the Configure popup or startup reports "At least one of read_raw_signals and
  read_haemo_signals must be on"

What to do:

- tick at least one of the `read_raw_signals` or `read_haemo_signals` checkboxes in the
  device's **Configure** popup

### Invalid channels in the DT9800 popup

Symptom:

- the **Configure** popup lists a problem about a channel row and **OK** is disabled (e.g.
  "Channel row 2: Max V must be greater than Min V")

What to do:

- check the table rules: unique names (ignoring case) without `< > : " / \ | ? *`, unique input
  numbers, `Max V` greater than `Min V`, positive `fs`, and at least one row

### Device connection failure

Symptom:

- a blocking error dialog appears during startup

What to do:

- verify device availability
- verify SDK host/port if using the SDK plugin
- verify the LSL stream exists if using the LSL plugin
- for the DT9800, verify the USB connection and that the board appears in the
  DT Device Collection Manager (Open Layers driver installed)
- retry after correcting the issue: the devices that did connect were disconnected again, so
  nothing is held in the meantime and other programs can use them
- if the error says a step "timed out after N s", the device did not answer within its time
  limit; check that it is switched on and reachable, or raise the device's own timeout setting
  if it has one (e.g. `discovery_timeout_s`)

If failure happens during an active recording session, wait for automatic restore retries before stopping the session manually.

### Calibration failure

Symptom:

- the calibration screen shows one or more failed devices, after a **Calibration failed**
  dialog

What to do:

- fix the device-side problem
- retry calibration from the calibration screen (the app stays there and the devices stay
  connected), or press **Back** to disconnect them

### Recording start failure

Symptom:

- connection succeeds, but recording still fails to start (an **Unable to start recording**
  dialog, then the configurations list)

What to do:

- read the error dialog details carefully
- check the output directory: it must be a folder you can write to
- verify the device is still connected and calibrated
- the devices that had started were stopped and all devices were disconnected, and no
  half-written recording files are left behind, so you can simply start again

### Experiment did not start

Symptom:

- the recording runs but the experiment's browser page doesn't open, or an error says the
  experiment ended right after starting

What to do:

- wait: it starts only when every device shows data (at most 15 s after the start)
- read the error popup and `logs/signal_recorder.log` (lines starting with `[experiment …]`):
  a CortiDesigner package needs Python 3.9 or newer (`py` or `python` on `PATH`)
- double-click the `start.bat` yourself to see whether it works outside Signal Recorder

### Device stalled during recording

Symptom:

- the reconnect banner names a device, and its chip in the header is red
- one device plot may temporarily freeze

What to do:

- wait for automatic restore/retry to complete (especially for Muse)
- if a device is reported stalled although its data is fine (e.g. it sends data in long
  bursts), raise its **Health check interval** in its **Configure** popup
- check device power/BLE/radio range and sensor placement
- if no recovery occurs after repeated retries, stop the session and start it again from the configurations list

## Tips for smooth operation

1. Start with the simulator preset if you want to test the workflow without hardware.
2. Save a named preset for each real device setup you use regularly.
3. Keep device names meaningful because they appear in filenames and signal labels.
4. Use pause when you want to keep monitoring data without writing it to disk.
5. Reduce the number of selected signals if you only need to monitor a small subset during recording.