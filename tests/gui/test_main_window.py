"""MainWindow: start-up, and a whole recording session through the real window."""

import asyncio
import json
import logging
import time
from pathlib import Path

import pytest
import qasync
import src.gui.main_window as mw
from src.gui.models.presets import DevicePreset, MarkerConfig, RecordingPreset
from src.gui.services.preset_store import PresetStore
from src.ui_common.ui_state import UiState
from src.ui_common.widgets import dialogs
from tests.helpers import FAKE_MODULE, LoopWatch, read_csv


@pytest.fixture
def make_window(qtbot, tmp_path, monkeypatch):
    """Build MainWindows on ``tmp_path/presets.json`` (new files get the Simulator preset).

    Blocking dialogs are recorded instead of shown: ``failures`` (exec'd message
    dialogs, e.g. a failed start) and ``warnings`` (``dialogs.inform``).
    """
    presets_file = tmp_path / "presets.json"
    monkeypatch.setattr(mw, "PresetStore", lambda: PresetStore(presets_file, seed_path=None))
    monkeypatch.setattr(mw, "UiState", lambda _file: UiState(tmp_path / "ui_state.ini"))
    failures, warnings = [], []
    monkeypatch.setattr(dialogs.MessageDialog, "exec",
                        lambda self: failures.append((self.windowTitle(), self.text())) or 0)
    monkeypatch.setattr(mw.dialogs, "inform",
                        lambda parent, title, text, **kwargs: warnings.append((title, text)))
    windows = []

    def factory():
        main_window = mw.MainWindow()  # closed below, not by qtbot (see there)
        main_window.failures, main_window.warnings = failures, warnings
        main_window.presets_file = presets_file
        windows.append(main_window)
        return main_window

    yield factory
    # closeEvent would schedule the async cleanup on the event loop, which is
    # not running here: clean up directly, then let the close through.
    for main_window in windows:
        if main_window.orchestrator is not None:
            main_window.orchestrator.dispose()
        main_window._cleanup_done = True
        main_window.close()
        main_window.deleteLater()


@pytest.fixture
def window(make_window):
    return make_window()


def test_window_starts_on_the_configurations_list(window):
    assert window.stack.currentIndex() == window.VIEW_HOME
    home = window.home_view
    assert home.selected_name() == "Simulator"
    assert [(c.device_name, c.class_name) for c in home.device_cards] == [("SpectrumC23Sim", "SpectrumC23Sim")]
    assert window.plugin_info["SpectrumC23Sim"]["simulator"]  # plugins describe themselves
    assert home.start_button.isEnabled() and home.edit_button.isEnabled()
    view = window.config_view
    assert {"SpectrumC23Sim", "DT9800", "MuseSAthena"} <= set(view._config_schemas)
    assert view._config_validator is not None


def test_unreadable_presets_file_is_reported_and_kept(make_window, tmp_path, caplog):
    presets_file = tmp_path / "presets.json"
    broken = '{"presets": [{"name": "Mine", "devices": ['
    presets_file.write_text(broken, encoding="utf-8")
    with caplog.at_level(logging.ERROR):
        window = make_window()
    errors = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("can't be read" in m and str(presets_file) in m for m in errors), errors
    assert window.home_view.selected_name() == "Simulator"  # shown instead
    assert presets_file.read_text(encoding="utf-8") == broken


def test_saving_a_preset_reports_store_errors(window):
    window.presets_file.write_text("not json", encoding="utf-8")
    window._save_preset(window.preset_store.list_presets()[0])
    assert window.warnings and window.warnings[-1][0] == "Configuration not saved"
    assert "can't be read" in window.warnings[-1][1]
    assert window.presets_file.read_text(encoding="utf-8") == "not json"


@pytest.fixture
def event_loop_for(qapp):
    """Run coroutines on a qasync loop, as the app does."""
    loop = qasync.QEventLoop(qapp)
    asyncio.set_event_loop(loop)
    yield loop
    loop.close()
    asyncio.set_event_loop(None)


def workers_alive(window):
    return [d.device_name for d in window.orchestrator.devices_ctrl.devices if d.worker_alive()]


@pytest.mark.slow
@pytest.mark.timeout(90)
def test_failed_start_releases_the_devices(window, event_loop_for, tmp_path):
    not_a_folder = tmp_path / "file.txt"
    not_a_folder.write_text("x")
    preset = window.preset_store.get_preset("Simulator")
    preset.output_dir = str(not_a_folder)  # the recording files can't be created

    event_loop_for.run_until_complete(window._start_from_config_async(preset))
    assert [title for title, _ in window.failures] == ["Unable to start recording"]
    assert "Recording did not start correctly" in window.failures[0][1]
    assert window.stack.currentIndex() == window.VIEW_HOME
    assert window.home_view.start_button.isEnabled()
    assert window.orchestrator.get_state().value == "idle"
    assert workers_alive(window) == []  # nothing holds the hardware


@pytest.mark.slow
@pytest.mark.timeout(90)
def test_failed_calibration_stays_on_the_calibration_screen(window, event_loop_for):
    preset = RecordingPreset(name="Cal", devices=[DevicePreset(
        FAKE_MODULE, "FakeDevice", "Fake", {"needs_calibration": True, "fail": ["calibrate"]},
        enabled_streams=["DATA"])])

    event_loop_for.run_until_complete(window._start_from_config_async(preset))
    assert [title for title, _ in window.failures] == ["Calibration failed"]
    assert window.stack.currentIndex() == window.VIEW_CALIBRATION
    assert window.orchestrator.get_state().value == "connected"
    view = window.calibration_view
    assert view.cards["Fake"].result == "failed" and view.cards["Fake"].result_label.text() == "Failed"
    assert view.retry_button.isEnabled() and view.back_button.isEnabled()
    assert not view.start_button.isEnabled()

    event_loop_for.run_until_complete(window._run_calibration_async())  # Retry
    assert len(window.failures) == 2 and window.stack.currentIndex() == window.VIEW_CALIBRATION

    event_loop_for.run_until_complete(window._back_to_config_async())  # Back
    assert window.stack.currentIndex() == window.VIEW_HOME
    assert window.orchestrator.get_state().value == "idle" and workers_alive(window) == []
    assert window.home_view.start_button.isEnabled()


@pytest.mark.slow
@pytest.mark.timeout(90)
def test_stop_and_close_keep_the_window_responsive(window, event_loop_for, tmp_path):
    """Before: Stop froze the window for up to the health check interval (3 s)."""
    preset = window.preset_store.get_preset("Simulator")
    preset.output_dir = str(tmp_path / "recordings")
    event_loop_for.run_until_complete(window._start_from_config_async(preset))
    assert window.stack.currentIndex() == window.VIEW_RECORDING
    event_loop_for.run_until_complete(asyncio.sleep(1.0))

    async def stop_and_close():
        async with LoopWatch() as watch:
            await window._stop_recording_async()
            await window._dispose_and_close_async()
        return watch.longest_block

    assert event_loop_for.run_until_complete(stop_and_close()) < 0.5
    assert workers_alive(window) == []


@pytest.mark.slow
@pytest.mark.timeout(90)
def test_recording_session_through_the_window(window, qapp, tmp_path):
    loop = qasync.QEventLoop(qapp)
    asyncio.set_event_loop(loop)
    try:
        preset = window.preset_store.get_preset("Simulator")
        preset.output_dir = str(tmp_path / "recordings")

        loop.run_until_complete(window._start_from_config_async(preset))
        assert window.failures == []
        assert window.stack.currentIndex() == window.VIEW_RECORDING

        loop.run_until_complete(asyncio.sleep(2.0))  # previews arrive as Qt signals
        assert window.recording_view.signal_count() == 61
        buffers = window.recording_view.plot_panel._signal_buffers
        assert len(buffers["SpectrumC23Sim:DATA:frame_counter"]) > 20
        units = window.recording_view.plot_panel._units  # from the plugin's channel details
        assert units and set(units.values()) <= {"V", "mol/l"}

        window._on_marker_clicked(1)
        loop.run_until_complete(window._stop_recording_async())
        assert window.stack.currentIndex() == window.VIEW_HOME
        assert window.failures == []
    finally:
        loop.close()
        asyncio.set_event_loop(None)

    (data,) = (tmp_path / "recordings").glob("recording_*_SpectrumC23Sim_DATA.csv")
    header, rows = read_csv(data)
    assert len(header) == 62 and len(rows) > 40
    (markers,) = (tmp_path / "recordings").glob("recording_*_markers.csv")
    (marker,) = [line.split(",") for line in markers.read_text().splitlines() if ",marker,1," in line]
    assert rows[0][0] < float(marker[0]) < rows[-1][0] + 1  # on the clock of the samples

    (session,) = (tmp_path / "recordings").glob("recording_*_session.json")
    manifest = json.loads(session.read_text(encoding="utf-8"))
    assert manifest["session"] == {"preset": "Simulator", "experiment": None}
    (entry,) = manifest["devices"]
    assert entry["plugin"] == {"directory": "spectrum_c23", "class": "SpectrumC23Sim"}
    assert entry["settings"]["health_check_interval_s"] == 3.0  # a device setting since M9
    assert entry["info"]["serial_number"] == "SIM-000"
    channels = entry["streams"][0]["channels"]
    assert len(channels) == 61
    assert any(c.get("details", {}).get("wavelength") for c in channels)  # structured, from the worker


@pytest.mark.timeout(90)
def test_an_xdf_recording_through_the_window(window, qapp, tmp_path):
    pyxdf = pytest.importorskip("pyxdf")
    loop = qasync.QEventLoop(qapp)
    asyncio.set_event_loop(loop)
    try:
        preset = window.preset_store.get_preset("Simulator")
        preset.output_dir = str(tmp_path / "recordings")
        preset.output_format = "xdf"
        loop.run_until_complete(window._start_from_config_async(preset))
        assert window.failures == [] and window.orchestrator.get_recording_stats()["output_format"] == "xdf"
        loop.run_until_complete(asyncio.sleep(2.0))
        window._on_marker_clicked(1)
        loop.run_until_complete(window._stop_recording_async())
        assert window.failures == []
    finally:
        loop.close()
        asyncio.set_event_loop(None)

    (path,) = (tmp_path / "recordings").iterdir()
    assert path.suffix == ".xdf"
    streams = {s["info"]["name"][0]: s for s in pyxdf.load_xdf(str(path), synchronize_clocks=False,
                                                                 dejitter_timestamps=False)[0]}
    data = streams["SpectrumC23Sim:DATA"]
    assert data["time_series"].shape[1] == 61 and len(data["time_stamps"]) > 40
    assert ["marker", "1", "1"] in streams["Events"]["time_series"]


def test_a_device_message_stays_in_a_toast_until_closed(window):
    window.bridge.on_device_notice("C23", "REST API runs on port 50123")
    (toast,) = window.toasts.toasts()
    assert (toast.title(), toast.text(), toast.kind) == ("C23", "REST API runs on port 50123", "info")
    assert toast.sticky and not toast.isHidden()  # stays until the user closes it
    assert window.failures == []  # not an error, and not a blocking exec()
    toast.close_button.click()
    assert window.toasts.toasts() == []


def test_a_device_marker_is_drawn_like_a_marker_button(window, monkeypatch):
    lines = []
    monkeypatch.setattr(window.recording_view.plot_panel, "add_marker_line", lambda t, label: lines.append((t, label)))
    window.bridge.on_device_marker("C23", "MARKERS", mw.shared_clock.now() - 1.0, 3, "stimulus")
    ((wall_time, label),) = lines
    assert label == "3"  # as for marker button 3
    assert abs(wall_time - (time.time() - 1.0)) < 0.05  # the plots run on wall-clock time


@pytest.mark.slow
@pytest.mark.timeout(90)
def test_device_markers_through_the_window(window, event_loop_for, tmp_path, monkeypatch):
    preset = RecordingPreset(
        name="Markers", output_dir=str(tmp_path / "recordings"),
        devices=[DevicePreset(FAKE_MODULE, "FakeDevice", "Fake", {"rate_hz": 50, "marker_period_s": 0.3},
                              enabled_streams=["DATA"])],
        markers=[MarkerConfig(1, "first"), MarkerConfig(2, "second")],
    )
    lines = []
    monkeypatch.setattr(window.recording_view.plot_panel, "add_marker_line",
                        lambda t, label: lines.append(label))
    event_loop_for.run_until_complete(window._start_from_config_async(preset))
    assert window.failures == [] and window.stack.currentIndex() == window.VIEW_RECORDING
    event_loop_for.run_until_complete(asyncio.sleep(1.2))
    signal_keys = [key for keys in window._stream_signal_keys.values() for key in keys]
    event_loop_for.run_until_complete(window._stop_recording_async())

    assert signal_keys and not [key for key in signal_keys if ":MARKERS:" in key]  # not a plotted signal
    assert lines[:2] == ["1", "2"]
    (markers_csv,) = (tmp_path / "recordings").glob("recording_*_markers.csv")
    text = markers_csv.read_text(encoding="utf-8")
    assert ",device_marker,1,first" in text and ",device_marker,2,second" in text  # the preset's names


class FakeLauncher:
    """Stands in for ExperimentLauncher: records what the window asks of it."""

    def __init__(self):
        self.started = []
        self.stopped = 0

    def start(self, path):
        self.started.append(path)

    def stop(self):
        self.stopped += 1


class StubOrchestrator:
    """Just what the experiment start needs: device status and markers."""

    def __init__(self, devices):
        self.devices = devices
        self.markers = []

    def get_devices_status(self):
        signals = [{"name": name, "is_reading": True, "streams": [{"name": "DATA", "kind": "signals"}]}
                   for name in self.devices]
        markers_only = {"name": "Cortiview", "is_reading": True, "streams": [{"name": "MARKERS", "kind": "markers"}]}
        return {"devices": [*signals, markers_only]}

    def add_marker(self, *marker):
        self.markers.append(marker)


@pytest.fixture
def armed(window, tmp_path):
    """Arm the experiment as after a start, with these recording devices."""
    path = str(tmp_path / "bh" / "start.bat")

    def arm(devices, timeout_s=15.0, experiment=path):
        window._experiment = FakeLauncher()
        window.orchestrator = StubOrchestrator(devices)
        window._active_preset = RecordingPreset(name="P", experiment_path=experiment)
        window.EXPERIMENT_DATA_TIMEOUT_S = timeout_s
        window._arm_experiment()
        return window._experiment

    arm.path = path
    yield arm
    window.orchestrator = None  # nothing to dispose


ROWS = [[1.0, 2.0]]


def test_the_experiment_starts_once_every_device_shows_data(window, armed):
    launcher = armed(["A", "B"])
    assert launcher.stopped == 1  # a new recording ends the previous experiment
    window._on_preview_samples("A", "DATA", ROWS)
    assert launcher.started == []  # B shows nothing yet (the marker-only device is not waited for)
    window._on_preview_samples("B", "DATA", ROWS)
    assert launcher.started == [armed.path]
    window._on_preview_samples("B", "DATA", ROWS)
    assert launcher.started == [armed.path]  # once
    (marker,) = window.orchestrator.markers
    assert marker[1:] == ("experiment_started", 0, "bh")  # in the markers CSV


def test_a_silent_device_delays_the_experiment_at_most_the_timeout(window, armed, qtbot):
    launcher = armed(["A", "Quiet"], timeout_s=0.3)
    window._on_preview_samples("A", "DATA", ROWS)
    qtbot.waitUntil(lambda: launcher.started == [armed.path], timeout=3000)
    toast = next(t for t in window.toasts.toasts() if "Quiet" in t.text())
    assert toast.text() == "The experiment started although no data has arrived yet from: Quiet."
    assert toast.kind == "warning" and toast.sticky and window.failures == []  # not blocking


def test_stop_before_the_data_cancels_the_experiment(window, armed):
    launcher = armed(["A"])
    window._cancel_pending_experiment()  # what Stop does
    window._on_preview_samples("A", "DATA", ROWS)
    assert launcher.started == []


def test_no_experiment_by_default(window, armed):
    launcher = armed(["A"], experiment="")
    window._on_preview_samples("A", "DATA", ROWS)
    assert launcher.started == [] and window.orchestrator.markers == []


def test_closing_the_app_ends_the_experiment(window):
    launcher = window._experiment = FakeLauncher()
    window.close()  # no orchestrator: closes at once
    assert launcher.stopped == 1


@pytest.mark.slow
@pytest.mark.timeout(90)
def test_experiment_through_the_window(window, event_loop_for, tmp_path):
    experiment = tmp_path / "bh" / "start.bat"
    preset = RecordingPreset(
        name="Exp", output_dir=str(tmp_path / "recordings"), experiment_path=str(experiment),
        devices=[DevicePreset(FAKE_MODULE, "FakeDevice", "Fake", {"rate_hz": 50}, enabled_streams=["DATA"])],
    )
    launcher = window._experiment = FakeLauncher()
    event_loop_for.run_until_complete(window._start_from_config_async(preset))
    assert window.failures == [] and window.stack.currentIndex() == window.VIEW_RECORDING
    event_loop_for.run_until_complete(asyncio.sleep(1.0))
    assert launcher.started == [str(experiment)]  # the device's samples arrived
    event_loop_for.run_until_complete(window._stop_recording_async())
    assert launcher.stopped == 1  # only the start ended a previous one: Stop leaves it running

    (markers,) = (tmp_path / "recordings").glob("recording_*_markers.csv")
    assert ",experiment_started,0,bh" in markers.read_text(encoding="utf-8")
    (session,) = (tmp_path / "recordings").glob("recording_*_session.json")
    assert json.loads(session.read_text(encoding="utf-8"))["session"]["experiment"] == str(experiment)


@pytest.mark.slow
@pytest.mark.timeout(90)
def test_the_header_shows_time_devices_and_battery_while_recording(window, event_loop_for, tmp_path):
    preset = RecordingPreset(name="Bat", output_dir=str(tmp_path / "recordings"), devices=[
        DevicePreset(FAKE_MODULE, "FakeDevice", "Fake", {"rate_hz": 50, "battery_percent": 12},
                     enabled_streams=["DATA"]),
        DevicePreset(FAKE_MODULE, "FakeDevice", "NoBattery", {"rate_hz": 50}, enabled_streams=["DATA"]),
    ])
    header = window.header
    assert header.chips == {} and header.elapsed_label.isHidden()
    event_loop_for.run_until_complete(window._start_from_config_async(preset))
    event_loop_for.run_until_complete(asyncio.sleep(1.5))  # the status refreshes every second
    assert header.location() == ("Bat", "Recording") and header.state == "recording"
    assert header.state_pill.text() == "● REC" and header.state_pill.property("state") in ("rec", "rec-dim")
    assert not header.pause_button.isHidden() and not header.stop_button.isHidden()
    assert not header.elapsed_label.isHidden() and header.elapsed_label.text().startswith("00:00:0")
    assert list(header.chips) == ["Fake", "NoBattery"]
    fake = header.chips["Fake"]
    assert fake.battery_label.text() == "12 %" and fake.battery_label.property("state") == "error"
    assert fake.toolTip().splitlines()[0] == "Fake" and "Battery: 12 % (very low)" in fake.toolTip()
    # Its rate once two status readings are in (one per second), "measuring…" before.
    assert any(line.startswith("DATA: ") and ("of 50 Hz" in line or "measuring" in line)
               for line in fake.toolTip().splitlines())
    assert fake.status_dot.property("state") == "ok"  # data flows
    assert header.chips["NoBattery"].battery_label.isHidden()
    event_loop_for.run_until_complete(window._stop_recording_async())
    assert header.chips == {} and header.elapsed_label.isHidden()  # only while recording
    assert header.location() == ("Configurations",)
    stopped = window.toasts.toasts()[-1]
    assert stopped.text() == f"Recording stopped. Files are in {tmp_path / 'recordings'}."


def test_add_then_edit_then_delete_a_configuration(window, monkeypatch):
    home, editor = window.home_view, window.config_view
    home.add_button.click()
    assert window.stack.currentIndex() == window.VIEW_CONFIG and editor.title() == "New configuration"
    editor.name_edit.setText("Lab")
    editor.output_dir_edit.setText("D:/lab")
    editor.save_button.click()
    assert window.stack.currentIndex() == window.VIEW_HOME
    assert home.selected_name() == "Lab" and home.output_dir_label.text() == "D:/lab"

    home.edit_button.click()
    assert editor.title() == "Edit configuration" and editor.name_edit.text() == "Lab"
    editor.name_edit.setText("Lab 2")  # rename
    editor.save_button.click()
    assert [p.name for p in window.preset_store.list_presets()] == ["Simulator", "Lab 2"]

    home.edit_button.click()
    asked = []
    monkeypatch.setattr(mw.dialogs, "confirm", lambda parent, title, text, **kw: asked.append((title, text, kw)) or True)
    editor.delete_button.click()
    assert asked == [("Delete configuration", "Delete the configuration 'Lab 2'? This can't be undone.",
                      {"action": "Delete", "danger": True})]
    assert [p.name for p in window.preset_store.list_presets()] == ["Simulator"]
    assert window.stack.currentIndex() == window.VIEW_HOME and home.selected_name() == "Simulator"


@pytest.mark.parametrize("answer, stays, saved_dir", [
    ("save", False, "D:/changed"),
    ("discard", False, "./recordings"),
    ("keep", True, "./recordings"),
])
def test_cancel_with_unsaved_changes_asks_first(window, monkeypatch, answer, stays, saved_dir):
    asked = []

    def choose(parent, title, text, choices, **kwargs):
        asked.append((title, text, [(c.key, c.label) for c in choices], kwargs))
        return answer

    monkeypatch.setattr(mw.dialogs, "choose", choose)
    window.home_view.edit_button.click()  # Simulator
    window.config_view.output_dir_edit.setText("D:/changed")
    window.config_view.cancel_button.click()
    assert asked == [("Unsaved changes", "Save changes to 'Simulator'?",
                      [("discard", "Discard changes"), ("keep", "Keep editing"), ("save", "Save")],
                      {"default": "save", "escape": "keep"})]
    expected_view = window.VIEW_CONFIG if stays else window.VIEW_HOME
    assert window.stack.currentIndex() == expected_view
    assert window.preset_store.get_preset("Simulator").output_dir == saved_dir


def test_cancel_without_changes_just_goes_back(window, monkeypatch):
    monkeypatch.setattr(mw.dialogs, "choose", lambda *a, **k: pytest.fail("asked"))
    window.home_view.edit_button.click()
    window.config_view.cancel_button.click()
    assert window.stack.currentIndex() == window.VIEW_HOME


def test_start_checks_the_selected_configuration(window, monkeypatch):
    started = []
    monkeypatch.setattr(window, "_start_from_config", started.append)
    window.preset_store.save_preset(RecordingPreset(name="Broken", devices=[
        DevicePreset("spectrum_c23", "SpectrumC23Sim", "Sim/1", {})]))
    window._reload_presets(selected_name="Broken")
    window.home_view.start_button.click()
    assert started == [] and window.warnings[-1] == (
        "Invalid device name", "Device row 1: the name 'Sim/1' must not contain '/'.")
    window._reload_presets(selected_name="Simulator")
    window.home_view.start_button.click()
    assert [p.name for p in started] == ["Simulator"]



def test_start_uses_the_devices_switched_on_the_list(window, monkeypatch):
    started = []
    monkeypatch.setattr(window, "_start_from_config", started.append)
    window.preset_store.save_preset(RecordingPreset(name="Two", devices=[
        DevicePreset("spectrum_c23", "SpectrumC23Sim", "A", {}),
        DevicePreset("spectrum_c23", "SpectrumC23Sim", "B", {}, enabled=False),
    ]))
    window._reload_presets(selected_name="Two")
    a, b = window.home_view.device_cards
    a.use_switch.click()  # A off, B on: for this run only
    b.use_switch.click()
    window.home_view.start_button.click()
    assert [(d.device_name, d.enabled) for d in started[-1].devices] == [("A", False), ("B", True)]
    assert window._run_switches == {"A": False, "B": True}
    saved = window.preset_store.get_preset("Two")
    assert [d.enabled for d in saved.devices] == [True, False]  # the configuration is not changed

    window._reload_presets(selected_name="Two")  # back on the list: still switched
    assert [c.used for c in window.home_view.device_cards] == [False, True]
    window.home_view.device_cards[1].use_switch.click()  # nothing left on
    window.home_view.start_button.click()
    assert len(started) == 1 and window.warnings[-1] == ("No device", "Switch on at least one device before starting.")

def test_the_header_says_where_you_are(window):
    header = window.header
    assert header.location() == ("Configurations",) and header.state == "idle"
    assert header.state_pill.text() == "Idle"
    window.home_view.edit_button.click()
    assert header.location() == ("Configurations", "Edit configuration")
    window.config_view.cancel_button.click()
    window.home_view.add_button.click()
    assert header.location() == ("Configurations", "New configuration")
    window._active_preset = window.preset_store.get_preset("Simulator")
    window._switch_view(window.VIEW_CALIBRATION)
    assert header.location() == ("Simulator", "Calibration")
    window.bridge.on_state_change("calibrating")
    assert header.state_pill.text() == "Calibrating" and header.state_pill.property("state") == "busy"


def test_confirmations_are_toasts_and_problems_are_dialogs(window, monkeypatch):
    window.home_view.edit_button.click()
    window.config_view.save_button.click()
    (saved,) = window.toasts.toasts()
    assert (saved.text(), saved.kind, saved.sticky) == ("Saved configuration: Simulator", "success", False)
    window.bridge.on_device_stalled("Berry", "PPG")  # a banner on the recording screen, no toast
    window.bridge.on_device_recovered("Berry", "PPG")
    assert [(t.text(), t.kind) for t in window.toasts.toasts()[1:]] == [("Berry (PPG) sends data again.", "success")]
    window.presets_file.write_text("not json", encoding="utf-8")
    window._save_preset(window.preset_store.list_presets()[0])
    assert window.warnings[-1][0] == "Configuration not saved"  # a dialog, not a toast


def test_errors_collect_in_one_window(window):
    window._on_log_popup("ERROR", "First problem")
    dialog = window._error_dialog
    assert isinstance(dialog, dialogs.MessageDialog) and not dialog.isModal()
    assert (dialog.title(), dialog.text(), dialog.kind) == ("Error", "First problem", "warning")
    window._on_log_popup("CRITICAL", "Second problem")
    assert window._error_dialog is dialog  # updated in place
    assert (dialog.title(), dialog.text(), dialog.kind) == ("Errors", "1. First problem\n2. Second problem", "error")
    dialog.button("ok").click()
    assert window._error_dialog is None and window._error_messages == []


def test_a_failed_start_shows_the_details_behind_a_button(window, monkeypatch):
    shown = []
    monkeypatch.setattr(dialogs.MessageDialog, "exec", lambda self: shown.append(self) or 0)
    window._last_error_message = "Fake: connect failed"
    window._show_start_failure_dialog("Could not connect to one or more devices.")
    (dialog,) = shown
    assert dialog.text() == "Could not connect to one or more devices."
    assert dialog.details() == "Fake: connect failed" and dialog.details_button.isVisibleTo(dialog)
    assert window.stack.currentIndex() == window.VIEW_HOME


def test_the_window_opens_as_it_was_left(make_window):
    first = make_window()
    first.resize(640, 480)  # within the offscreen screen (restoring keeps it on screen)
    first.move(40, 60)
    first._remember_window()
    second = make_window()
    assert (second.width(), second.height()) == (640, 480)
    assert first.ui_state.file_path == second.ui_state.file_path



def test_the_progress_panel_follows_each_device_and_cancels_the_start(window):
    panel = window.progress_panel
    window._open_progress("start", "Starting Simulator", ["Sim"], cancellable=True)
    assert not panel.isHidden() and not window.stack.isEnabled() and not window.header.isEnabled()
    window.bridge.on_progress("Sim: connect started", {"device": "Sim", "step": "connect", "status": "started"})
    window.bridge.on_progress("Added device: Sim", {})  # other progress: only logged
    assert panel.rows["Sim"].text == "Connecting…"
    window.bridge.on_state_change("connecting")
    assert panel.state_label.text() == "Connecting to the devices…"

    class Task:
        cancelled = False

        def done(self):
            return False

        def cancel(self):
            self.cancelled = True

    window._startup_task = task = Task()
    panel.cancel_button.click()
    assert task.cancelled

    window._close_stop_dialog()  # another flow's end leaves it open
    assert not panel.isHidden()
    window._close_startup_dialog()
    assert panel.isHidden() and window.stack.isEnabled() and window.header.isEnabled()


@pytest.mark.slow
@pytest.mark.timeout(90)
def test_start_and_stop_show_every_device_in_the_progress_panel(window, event_loop_for, tmp_path):
    preset = RecordingPreset(name="Two", output_dir=str(tmp_path / "recordings"), devices=[
        DevicePreset(FAKE_MODULE, "FakeDevice", "A", {"rate_hz": 50}, enabled_streams=["DATA"]),
        DevicePreset(FAKE_MODULE, "FakeDevice", "B", {"rate_hz": 50}, enabled_streams=["DATA"]),
    ])
    panel = window.progress_panel
    seen = {}

    async def start():
        window._start_from_config(preset)
        seen["opened"] = (not panel.isHidden(), panel.title_label.text(), list(panel.rows),
                          window.stack.isEnabled(), panel.cancel_button.isVisibleTo(panel))
        await window._startup_task
        seen["started"] = {name: row.text for name, row in panel.rows.items()}

    event_loop_for.run_until_complete(start())
    assert seen["opened"] == (True, "Starting Two", ["A", "B"], False, True)
    assert seen["started"] == {"A": "Started", "B": "Started"}
    assert panel.isHidden() and window.stack.isEnabled() and window.stack.currentIndex() == window.VIEW_RECORDING

    async def stop():
        window._stop_recording()
        seen["stopping"] = (panel.title_label.text(), panel.cancel_button.isVisibleTo(panel))
        while not panel.isHidden():
            await asyncio.sleep(0.05)

    event_loop_for.run_until_complete(asyncio.wait_for(stop(), 30))
    assert seen["stopping"] == ("Stopping the recording", False)
    assert {name: row.text for name, row in panel.rows.items()} == {"A": "Disconnected", "B": "Disconnected"}
    assert window.stack.currentIndex() == window.VIEW_HOME



@pytest.mark.slow
@pytest.mark.timeout(90)
def test_a_device_switched_off_on_the_list_is_not_recorded(window, event_loop_for, tmp_path):
    window.preset_store.save_preset(RecordingPreset(name="Two", output_dir=str(tmp_path), devices=[
        DevicePreset(FAKE_MODULE, "FakeDevice", "A", {"rate_hz": 50}, enabled_streams=["DATA"]),
        DevicePreset(FAKE_MODULE, "FakeDevice", "B", {"rate_hz": 50}, enabled_streams=["DATA"]),
    ]))
    window._reload_presets(selected_name="Two")
    window.home_view.device_cards[1].use_switch.click()  # B off for this run

    async def start_and_stop():
        window.home_view.start_button.click()
        await window._startup_task
        devices = window._session_devices()
        window._stop_recording()
        while window.stack.currentIndex() != window.VIEW_HOME:
            await asyncio.sleep(0.05)
        return devices

    assert event_loop_for.run_until_complete(asyncio.wait_for(start_and_stop(), 60)) == ["A"]
    (manifest,) = tmp_path.glob("recording_*_session.json")
    session = json.loads(manifest.read_text(encoding="utf-8"))["session"]
    assert session["preset"] == "Two" and session["devices_switched_for_run"] == {"B": False}
    assert [path.name.split("_", 3)[3] for path in sorted(tmp_path.glob("recording_*.csv"))] == [
        "A_DATA.csv", "markers.csv"]

def test_duplicate_a_configuration(window):
    window.home_view.duplicate_requested.emit("Simulator")
    window.home_view.duplicate_requested.emit("Simulator")
    names = [p.name for p in window.preset_store.list_presets()]
    assert names == ["Simulator", "Simulator (copy)", "Simulator (copy 2)"]
    assert window.home_view.selected_name() == "Simulator (copy 2)"
    original, copy = window.preset_store.get_preset("Simulator"), window.preset_store.get_preset("Simulator (copy)")
    assert {**copy.to_dict(), "name": "Simulator"} == original.to_dict()
    assert window.toasts.toasts()[-1].text() == "Duplicated as Simulator (copy 2)"


def test_delete_from_the_list(window, monkeypatch):
    window.home_view.duplicate_requested.emit("Simulator")
    monkeypatch.setattr(mw.dialogs, "confirm", lambda *a, **k: True)
    window.home_view.build_menu("Simulator (copy)").actions()[2].trigger()  # Delete
    assert [p.name for p in window.preset_store.list_presets()] == ["Simulator"]
    assert window.stack.currentIndex() == window.VIEW_HOME


def test_open_the_output_folder(window, monkeypatch, tmp_path):
    opened = []
    monkeypatch.setattr(mw.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    window.home_view.open_folder_requested.emit(str(tmp_path / "not yet"))
    assert opened == [] and "does not exist yet" in window.toasts.toasts()[-1].text()
    window.home_view.open_folder_requested.emit(str(tmp_path))
    assert [Path(p) for p in opened] == [tmp_path]



def test_the_header_says_when_there_are_unsaved_changes(window, monkeypatch):
    note = window.header.note_label
    window.home_view.edit_button.click()
    assert note.isHidden()
    window.config_view.output_dir_edit.setText("D:/elsewhere")
    assert note.text() == "● Unsaved changes" and not note.isHidden()
    window.config_view.output_dir_edit.setText("./recordings")  # as it was
    assert note.isHidden()
    window.config_view.output_dir_edit.setText("D:/elsewhere")
    monkeypatch.setattr(mw.dialogs, "choose", lambda *a, **k: "discard")
    window.config_view.cancel_button.click()
    assert window.stack.currentIndex() == window.VIEW_HOME and note.isHidden()


class MarkerSink:
    """A stand-in orchestrator that records markers."""

    def __init__(self):
        self.markers = []

    def add_marker(self, timestamp, kind, number, name):
        self.markers.append((timestamp, kind, number, name))


def test_stop_asks_first(window, monkeypatch):
    stopped, asked = [], []
    monkeypatch.setattr(window, "_stop_recording", lambda: stopped.append(True))
    monkeypatch.setattr(mw.dialogs, "confirm", lambda parent, title, text, **kw: asked.append((title, kw)) or False)
    window._ask_to_stop()
    assert stopped == [] and asked == [("Stop recording", {"action": "Stop", "danger": True})]
    monkeypatch.setattr(mw.dialogs, "confirm", lambda *a, **k: True)
    window._ask_to_stop()
    assert stopped == [True]


def test_the_header_pauses_and_resumes(window, monkeypatch):
    calls = []
    monkeypatch.setattr(window, "_pause_recording", lambda: calls.append("pause"))
    monkeypatch.setattr(window, "_resume_recording", lambda: calls.append("resume"))
    window.bridge.on_state_change("recording")
    assert not window.header.pause_button.isHidden() and window.header.pause_button.text() == "Pause"
    window._toggle_pause()
    window.bridge.on_state_change("paused")
    assert window.header.pause_button.text() == "Resume" and not window.recording_view.paused_banner.isHidden()
    window._toggle_pause()
    window.bridge.on_state_change("stopping")
    assert calls == ["pause", "resume"] and window.header.pause_button.isHidden()


def test_a_note_gets_the_time_typing_started(window, monkeypatch):
    window.orchestrator = MarkerSink()
    times = iter([100.0, 200.0])
    monkeypatch.setattr(window, "_current_timestamp", lambda: next(times))
    window.recording_view.note_started.emit()  # first character typed (t = 100)
    window.recording_view.note_submitted.emit("subject moved")  # Enter later
    assert window.orchestrator.markers == [(100.0, "note", 0, "subject moved")]
    assert window.recording_view.recent()[0].endswith("Note: subject moved")
    window.orchestrator = None  # the fixture's teardown has nothing to dispose


def test_markers_go_to_the_recent_list(window):
    window.orchestrator = MarkerSink()
    window._active_preset = RecordingPreset(name="P", markers=[MarkerConfig(2, "Task")])
    window.recording_view.set_markers(window._active_preset.markers)
    window.recording_view.marker_tile(2).click()
    window.bridge.on_device_marker("C23", "MARKERS", 5.0, 7, "7")
    assert [kind for _, kind, _, _ in window.orchestrator.markers] == ["marker"]
    assert [line.split("   ", 1)[1] for line in window.recording_view.recent()] == ["7  7 · C23", "2  Task"]
    window.orchestrator = None


def test_slow_streams_and_reconnects_show_on_the_chips_and_banner(window, monkeypatch):
    monkeypatch.setattr(window, "_refresh_runtime_status", lambda: None)  # no session here
    monkeypatch.setattr(window, "_session_devices", lambda: ["Berry", "C23"])
    window.bridge.on_stream_rate("Berry", "PPG", 45, True)
    window.bridge.on_stream_rate("Berry", "PPG", 40, True)  # still slow: one toast
    assert window._slow_streams == {("Berry", "PPG"): 40}
    assert [t.text() for t in window.toasts.toasts()] == [
        "Berry PPG is slow: 45 % of its sampling rate. Recording goes on."]
    window.bridge.on_stream_rate("Berry", "PPG", 98, False)
    assert window._slow_streams == {}

    banner = window.recording_view.reconnect_label
    window.bridge.on_device_stalled("Berry", "PPG")
    assert banner.text().startswith("Reconnecting <b>Berry</b> (no data since ")
    assert "Berry:PPG" in window.recording_view.plot_panel._stalled  # shaded on its plots
    window.bridge.on_restore_attempt("Berry", 2, "soft")
    assert "(attempt 2, no data since" in banner.text() and banner.text().endswith("The other devices keep recording.")
    assert window._reconnecting["Berry"]["attempt"] == 2
    window.bridge.on_restore_succeeded("Berry")
    assert window.recording_view.reconnect_banner.isHidden() and window._reconnecting == {}
    window.bridge.on_device_recovered("Berry", "PPG")
    assert window.recording_view.plot_panel._stalled == {}


@pytest.mark.parametrize("detail, unit", [
    ({"unit": "%"}, "%"), ({"description": "x"}, ""), ("pleth", ""), ({"unit": None}, ""),
])
def test_the_unit_of_a_channel(detail, unit):
    assert mw.signal_unit(detail) == unit


def test_the_unit_of_a_dataclass_channel():
    from src.plugins.devices.spectrum_c23.models import Channel
    assert mw.signal_unit(Channel(label="S1-D1 760", unit="V")) == "V"


def test_the_side_panel_is_remembered(make_window):
    first = make_window()
    first.recording_view.toggle_side_panel()  # hide it
    assert first.ui_state.flag("recording_side_panel", True) is False
    second = make_window()
    assert second.recording_view.side_panel.isHidden()


def test_the_plot_frame_rate_grid_and_view_are_remembered(make_window):
    first = make_window()
    assert first.recording_view.frame_rate() == 10 and first.recording_view.plot_view() == "grid"  # the defaults
    first.recording_view.fps_buttons.button(20).click()
    first.recording_view.grid_button.click()
    first.recording_view.view_buttons.button(1).click()  # Stacked
    second = make_window()
    assert second.recording_view.frame_rate() == 20 and second.recording_view.plot_panel.frame_rate == 20
    assert not second.recording_view.grid_button.isChecked()
    assert second.recording_view.plot_view() == "stacked" and second.recording_view.plot_panel.view == "stacked"


def test_building_the_hdf5_file_shows_in_the_stop_panel(window):
    panel = window.progress_panel
    window.bridge.on_progress("Building the HDF5 file", {"step": "output", "status": "started", "fraction": 0.42})
    assert panel.state_label.text() == "Building the HDF5 file… 42 %"
    window.bridge.on_progress("Building the HDF5 file", {"step": "output", "status": "done", "fraction": 1.0})
    assert panel.state_label.text() == "Building the HDF5 file: done"
    window.bridge.on_progress("Building the HDF5 file", {"step": "output", "status": "failed", "fraction": 1.0})
    assert panel.state_label.text() == "Building the HDF5 file: failed (kept as XDF)"


@pytest.mark.timeout(90)
def test_an_hdf5_recording_through_the_window(window, qapp, tmp_path):
    loop = qasync.QEventLoop(qapp)
    asyncio.set_event_loop(loop)
    try:
        preset = window.preset_store.get_preset("Simulator")
        preset.output_dir = str(tmp_path / "recordings")
        preset.output_format = "hdf5"
        preset.hdf5_snirf = True  # the simulator has no probe: no SNIRF group, nothing else changes
        loop.run_until_complete(window._start_from_config_async(preset))
        assert window.failures == [] and window.orchestrator.recording_ctrl.snirf is True
        loop.run_until_complete(asyncio.sleep(2.0))
        window._on_marker_clicked(1)
        loop.run_until_complete(window._stop_recording_async())
        assert window.failures == []
    finally:
        loop.close()
        asyncio.set_event_loop(None)

    (path,) = (tmp_path / "recordings").iterdir()
    assert path.suffix == ".h5"
    from src.recording_io import open_session
    reader = open_session(path)
    data = reader.read("SpectrumC23Sim:DATA")
    assert data.values.shape[1] == 61 and len(data) > 40
    assert [e.kind for e in reader.session.events].count("marker") == 1
    reader.close()
    assert window.home_view.last_session_label.text().endswith("· 1 file")
