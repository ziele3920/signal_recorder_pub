"""RecordingOrchestrator: state machine, rollback, calibration and restore (in-process devices)."""

import asyncio
import csv
import json

import pytest

from tests.fakes.fake_device import FakeDevice
from tests.helpers import Events, LoopWatch, async_wait_until, read_csv


@pytest.fixture
def quick_grace(monkeypatch):
    """A short start-up grace, for tests whose fake stalls after a few samples.

    Those samples can all arrive before health monitoring starts; the stream
    then counts as never having sent data and gets STARTUP_GRACE_S (10 s)
    before it is reported stalled, longer than these tests wait.
    """
    from src.backend.device_health_monitor import DeviceHealthMonitor

    monkeypatch.setattr(DeviceHealthMonitor, "STARTUP_GRACE_S", 0.5)


def run(orchestrator, scenario):
    """Run ``scenario()`` and always shut the orchestrator down (stops threads/devices)."""

    async def main():
        try:
            await scenario()
        finally:
            await orchestrator.shutdown()

    asyncio.run(main())


def data_file(tmp_path, device, stream="DATA"):
    matches = list((tmp_path / "recordings").glob(f"recording_*_{device}_{stream}.csv"))
    assert len(matches) == 1, matches
    return matches[0]


def markers(tmp_path):
    (path,) = (tmp_path / "recordings").glob("recording_*_markers.csv")
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))[1:]


def session_file(tmp_path):
    (path,) = (tmp_path / "recordings").glob("recording_*_session.json")
    return json.loads(path.read_text(encoding="utf-8"))


def test_full_session(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    device = FakeDevice(device_name="F1", rate_hz=100)

    async def scenario():
        assert orchestrator.add_device(device)
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording(session_info={"preset": "Lab"})
        await asyncio.sleep(0.4)
        assert await orchestrator.pause_recording()
        await asyncio.sleep(0.4)
        assert await orchestrator.resume_recording()
        orchestrator.add_marker(1.0, "marker", 1, "one")
        await asyncio.sleep(0.4)
        assert orchestrator.get_recording_stats()["is_recording"]
        assert await orchestrator.stop_recording()
        assert await orchestrator.disconnect_all()

    run(orchestrator, scenario)

    assert events.states[:10] == [
        "connecting", "connected", "starting", "recording", "paused", "recording",
        "stopping", "connected", "disconnecting", "idle",
    ]
    assert events.errors == []
    assert device.calls == ["connect", "start", "stop", "disconnect"]
    assert events.previews and all(p[:2] == ("F1", "DATA") for p in events.previews)

    header, rows = read_csv(data_file(tmp_path, "F1"))
    assert header == ["timestamp", "ch0", "ch1"]
    counters = [row[1] for row in rows]
    assert counters[0] == 0 and all(row[2] == row[1] + 1 for row in rows)
    gaps = [b - a for a, b in zip(counters, counters[1:])]
    assert min(gaps) == 1
    assert [g for g in gaps if g > 1] and len([g for g in gaps if g > 1]) == 1  # only the pause
    assert max(gaps) >= 15  # ~0.4 s at 100 Hz was not written

    # Pause and resume are logged, on the clock of the samples, around the gap.
    (pause_t, *pause), (resume_t, *resume), marker = markers(tmp_path)
    assert (pause, resume, marker) == (["pause", "0", ""], ["resume", "0", ""], ["1.0", "marker", "1", "one"])
    gap = next(i for i, g in enumerate(gaps) if g > 1)
    assert rows[gap][0] <= float(pause_t) and rows[gap + 1][0] >= float(resume_t) - 0.2

    manifest = session_file(tmp_path)
    assert manifest["session"] == {"preset": "Lab"} and manifest["app"]["name"] == "Signal Recorder"
    assert 0.3 < manifest["paused_s"] < 1.5 and manifest["duration_s"] > manifest["paused_s"]
    (entry,) = manifest["devices"]
    assert entry["name"] == "F1" and entry["info"]["serial_number"] == "FAKE-F1"
    (stream,) = entry["streams"]
    assert stream["file"] == data_file(tmp_path, "F1").name
    assert stream["rows_written"] == len(rows)
    assert (stream["first_timestamp"], stream["last_timestamp"]) == (rows[0][0], rows[-1][0])


def test_invalid_transitions_are_refused(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)

    async def scenario():
        assert not await orchestrator.start_recording()
        assert not await orchestrator.calibrate_all()
        assert not await orchestrator.pause_recording()
        assert not await orchestrator.stop_recording()
        assert not await orchestrator.connect_all()  # no devices yet
        assert orchestrator.add_device(FakeDevice(device_name="Dev"))
        assert await orchestrator.connect_all()
        assert not orchestrator.add_device(FakeDevice(device_name="Other"))
        assert not await orchestrator.resume_recording()

    run(orchestrator, scenario)
    assert events.errors == [
        "Cannot start recording from state: idle",
        "Cannot calibrate from state: idle",
        "Cannot pause recording from state: idle",
        "Cannot stop recording from state: idle",
        "No devices added. Add devices first.",
        "Cannot add devices while in state: connected",
        "Cannot resume recording from state: connected",
    ]


def test_device_names_are_checked(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    assert orchestrator.add_device(FakeDevice(device_name="Dev"))
    assert not orchestrator.add_device(FakeDevice(device_name="dev"))
    assert not orchestrator.add_device(FakeDevice(device_name="a:b"))
    assert events.errors == [
        "Device name 'dev' is already used (device names must be unique, ignoring case)",
        "Device name 'a:b' must not contain ':'",
    ]


def test_failed_connect_disconnects_every_device(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    ok = FakeDevice(device_name="Ok")
    bad = FakeDevice(device_name="Bad", fail=["connect"])

    async def scenario():
        orchestrator.add_device(ok)
        orchestrator.add_device(bad)
        assert not await orchestrator.connect_all()
        assert orchestrator.get_state().value == "idle"
        assert not ok.is_connected()
        bad.fail.discard("connect")  # e.g. the headset was switched on
        assert await orchestrator.connect_all()  # a retry works from IDLE

    run(orchestrator, scenario)
    assert events.states[:5] == ["connecting", "disconnecting", "idle", "connecting", "connected"]
    assert events.errors == ["Failed to connect devices: Bad"]
    assert ok.calls[:2] == ["connect", "disconnect"]
    assert bad.calls[:2] == ["connect", "disconnect"]  # releases what it half-opened


def test_failed_clean_up_after_a_failed_connect_is_an_error(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)

    async def scenario():
        orchestrator.add_device(FakeDevice(device_name="Stuck", fail=["disconnect"]))
        orchestrator.add_device(FakeDevice(device_name="Bad", fail=["connect"]))
        assert not await orchestrator.connect_all()
        assert orchestrator.get_state().value == "error"

    run(orchestrator, scenario)
    assert events.errors == ["Failed to connect devices: Bad", "Could not disconnect Stuck after the failure"]


def test_calibration_flow(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    device = FakeDevice(device_name="Cal", needs_calibration=True)

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all(auto_calibrate=False)
        assert orchestrator.get_devices_status()["calibration_pending"] == ["Cal"]
        assert not await orchestrator.start_recording()  # not calibrated: refuses to start
        assert orchestrator.get_state().value == "connected"
        assert await orchestrator.calibrate_all()
        status = orchestrator.get_devices_status()
        assert status["calibration_pending"] == []
        assert status["devices"][0]["calibration_report"]["summary"] == "Cal calibrated"
        assert await orchestrator.start_recording()
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert "Calibration required before recording" in events.progress
    assert "Failed to start reading: Cal" in events.errors
    assert events.states.count("calibrating") == 1


def test_failed_auto_calibration_disconnects(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    device = FakeDevice(device_name="Cal", needs_calibration=True, fail=["calibrate"])

    async def scenario():
        orchestrator.add_device(device)
        assert not await orchestrator.connect_all(auto_calibrate=True)
        assert orchestrator.get_state().value == "idle"

    run(orchestrator, scenario)
    assert events.errors == ["Failed to calibrate devices: Cal"]
    assert device.calls[:3] == ["connect", "calibrate", "disconnect"] and not device.is_connected()


def test_failed_calibration_can_be_retried(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    device = FakeDevice(device_name="Cal", needs_calibration=True, fail=["calibrate"])

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all(auto_calibrate=False)
        assert not await orchestrator.calibrate_all()
        assert orchestrator.get_state().value == "connected" and device.is_connected()
        device.fail.discard("calibrate")
        assert await orchestrator.calibrate_all()
        assert await orchestrator.start_recording()
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert events.errors == ["Failed to calibrate devices: Cal"]


def test_csv_failure_rolls_back_reading(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    # "A_B" + "C" and "A" + "B_C" would share one file: recording refuses to start.
    first = FakeDevice(device_name="A_B", streams=["C"])
    second = FakeDevice(device_name="A", streams=["B_C"])

    async def scenario():
        orchestrator.add_device(first)
        orchestrator.add_device(second)
        assert await orchestrator.connect_all()
        assert not await orchestrator.start_recording()
        assert orchestrator.get_state().value == "connected"

    run(orchestrator, scenario)
    assert events.errors == ["Failed to start recording"]
    for device in (first, second):
        assert device.calls[:3] == ["connect", "start", "stop"] and not device.is_reading()


def test_stalled_device_is_restored(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator(health_check_interval_s=0.3)
    events = Events(orchestrator)
    device = FakeDevice(device_name="Dev", rate_hz=100, stall_after=30)

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: events.restore_succeeded == ["Dev"], timeout=10)
        assert await async_wait_until(lambda: ("Dev", "DATA") in events.recovered, timeout=5)
        await asyncio.sleep(0.3)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert events.stalled == [("Dev", "DATA")]
    assert "restore" in device.calls and events.restore_failed == []
    _, rows = read_csv(data_file(tmp_path, "Dev"))
    assert len(rows) > 40  # data kept being recorded after the restore
    logged = markers(tmp_path)
    assert [row[1:] for row in logged] == [
        ["stalled", "0", "Dev/DATA"], ["reconnect", "1", "Dev: soft restore"], ["recovered", "0", "Dev/DATA"],
    ]
    stall_t = float(logged[0][0])
    assert rows[29][0] < stall_t < rows[30][0]  # detected inside the gap after sample 29


def test_each_device_is_checked_with_its_own_interval(make_orchestrator, quick_grace):
    orchestrator = make_orchestrator(health_check_interval_s=0.2)
    events = Events(orchestrator)
    quick = FakeDevice(device_name="Quick", rate_hz=100, stall_after=10)
    patient = FakeDevice(device_name="Patient", rate_hz=100, stall_after=10)
    patient.health_check_interval_s = 30.0  # its device setting

    async def scenario():
        orchestrator.add_device(quick)
        orchestrator.add_device(patient)
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: events.stalled, timeout=5)
        await asyncio.sleep(1.0)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert events.stalled == [("Quick", "DATA")]  # Patient may be silent for 30 s
    assert "restore" in quick.calls and "restore" not in patient.calls


def test_a_slow_stream_is_recorded_but_not_reconnected(make_orchestrator, tmp_path, caplog):
    orchestrator = make_orchestrator(health_check_interval_s=0.3)
    orchestrator.health_monitor.RATE_WINDOW_MIN_S = 0.5
    events = Events(orchestrator)
    device = FakeDevice(device_name="Dev", rate_hz=100)

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all()
        device.get_stream("DATA").set_sampling_rate(400.0)  # claims 400 Hz, sends 100 Hz
        assert await orchestrator.start_recording()
        await asyncio.sleep(1.5)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert events.stalled == [] and "restore" not in device.calls
    ((_, kind, percent, name),) = markers(tmp_path)  # reported once
    assert (kind, name) == ("rate_low", "Dev/DATA") and 15 <= int(percent) <= 40
    assert "Stream Dev/DATA delivers only" in caplog.text
    ((device_name, stream, rate_percent, low),) = events.rates  # also told to the GUI
    assert (device_name, stream, low) == ("Dev", "DATA", True) and rate_percent == int(percent)


def test_device_messages_reach_the_user_once_per_session(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    device = FakeDevice(device_name="Dev", notice_on_connect="Port 8888 is in use")

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all()
        assert events.notices == [("Dev", "Port 8888 is in use")]
        assert await orchestrator.disconnect_all()
        assert await orchestrator.connect_all()  # says it again

    run(orchestrator, scenario)
    assert events.notices == [("Dev", "Port 8888 is in use")]


def test_a_message_from_a_failed_connect_is_shown_too(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    device = FakeDevice(device_name="Dev", notice_on_connect="hello", fail=["connect"])

    async def scenario():
        orchestrator.add_device(device)
        assert not await orchestrator.connect_all()

    run(orchestrator, scenario)
    assert events.notices == [("Dev", "hello")]


def test_device_markers_are_saved_and_reported(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator(health_check_interval_s=0.2)
    events = Events(orchestrator)
    device = FakeDevice(device_name="Dev", rate_hz=100, marker_period_s=0.3)
    kinds = {}

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all()
        kinds.update({s["name"]: s["kind"] for s in orchestrator.get_devices_status()["devices"][0]["streams"]})
        assert await orchestrator.start_recording(marker_names={1: "first", 2: "second"})
        assert await async_wait_until(lambda: len(events.markers) >= 3, timeout=5)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert kinds == {"DATA": "signals", "MARKERS": "markers"}
    assert events.markers[:3] == [("Dev", "MARKERS", 1, "first"), ("Dev", "MARKERS", 2, "second"),
                                  ("Dev", "MARKERS", 3, "3")]
    assert events.stalled == []  # 0.3 s between markers, 0.2 s health check: not watched
    rows = [row for row in markers(tmp_path) if row[1] == "device_marker"]
    assert [row[2:] for row in rows[:3]] == [["1", "first"], ["2", "second"], ["3", "3"]]
    assert not list((tmp_path / "recordings").glob("*_Dev_MARKERS.csv"))


def test_stop_and_disconnect_keep_the_event_loop_responsive(make_orchestrator):
    """The GUI shares this loop: Stop must not freeze it (before: up to the 3 s health interval)."""
    orchestrator = make_orchestrator()  # default 3 s health check interval
    blocked = {}

    async def scenario():
        orchestrator.add_device(FakeDevice(device_name="A"))
        orchestrator.add_device(FakeDevice(device_name="B", streams=["X", "Y"]))
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        await asyncio.sleep(0.5)  # the health monitor is mid-interval
        async with LoopWatch() as watch:
            assert await orchestrator.stop_recording()
            assert await orchestrator.disconnect_all()
        blocked["stop"] = watch.longest_block

    run(orchestrator, scenario)
    assert blocked["stop"] < 0.3, blocked


def stall_errors(events):
    return [e for e in events.errors if "stopped receiving data" in e or e.startswith("Restore connection")]


def test_stop_during_a_restore_cancels_it(make_orchestrator, quick_grace):
    """Stop pressed while "Reconnecting…": the restore must not start the device again."""
    orchestrator = make_orchestrator(health_check_interval_s=0.2)
    events = Events(orchestrator)
    device = FakeDevice(device_name="Dev", rate_hz=100, stall_after=10, delay_s={"restore": 3.0})
    after_stop = {}

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: "restore" in device.calls, timeout=5)  # restore under way
        started = asyncio.get_running_loop().time()
        assert await orchestrator.stop_recording()
        after_stop["seconds"] = asyncio.get_running_loop().time() - started
        after_stop["state"] = orchestrator.get_state().value
        await asyncio.sleep(3.5)  # longer than the cancelled restore would have taken
        after_stop["reading"] = device.is_reading()
        after_stop["calls"] = list(device.calls)

    run(orchestrator, scenario)
    assert after_stop["state"] == "connected"
    assert after_stop["seconds"] < 1.0  # the restore was cancelled, not waited out
    assert after_stop["reading"] is False
    assert after_stop["calls"] == ["connect", "start", "restore", "stop"]  # never restarted
    assert [e for e in events.errors if e not in stall_errors(events)] == []
    assert events.restore_succeeded == []


def test_no_restore_is_scheduled_once_recording_stopped(make_orchestrator):
    orchestrator = make_orchestrator()
    device = FakeDevice(device_name="Dev")

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        assert await orchestrator.stop_recording()
        orchestrator._handle_device_stalled("Dev", "DATA")  # a late stall report
        await asyncio.sleep(0.2)
        assert orchestrator._restore_tasks == {}

    run(orchestrator, scenario)
    assert "restore" not in device.calls


def test_automatic_restore_does_not_need_set_callbacks(make_orchestrator, quick_grace):
    orchestrator = make_orchestrator(health_check_interval_s=0.2)  # no set_callbacks()
    device = FakeDevice(device_name="Dev", rate_hz=100, stall_after=10)

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: "restore" in device.calls, timeout=5)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)


def restore_spy(orchestrator, monkeypatch, fresh_worker_fixes=None):
    """Record the force_recycle flag of each restore attempt.

    In-process devices can't be recycled, so ``fresh_worker_fixes(device)`` stands in
    for what a fresh worker would do when a recycle is asked for.
    """
    asked = []
    real_attempt = orchestrator.devices_ctrl.attempt_device_restore

    async def attempt(device_name, force_recycle=False):
        asked.append(force_recycle)
        if force_recycle and fresh_worker_fixes is not None:
            fresh_worker_fixes()
            return "recycle"
        return await real_attempt(device_name)

    monkeypatch.setattr(orchestrator.devices_ctrl, "attempt_device_restore", attempt)
    monkeypatch.setattr(orchestrator.devices_ctrl, "connection_restore_interval", 1.0)
    return asked


def test_an_unconfirmed_soft_restore_escalates_to_a_worker_restart(make_orchestrator, quick_grace, monkeypatch):
    orchestrator = make_orchestrator(health_check_interval_s=0.2)
    events = Events(orchestrator)
    device = FakeDevice(device_name="Dev", rate_hz=100, stall_after=10, restore_fixes_stall=False)

    def fresh_worker():
        device.stall_after = None

    asked = restore_spy(orchestrator, monkeypatch, fresh_worker_fixes=fresh_worker)

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: events.restore_succeeded == ["Dev"], timeout=15)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    # The soft restore said "restored" but no data came: the next attempt restarts the worker.
    assert asked == [False, True]
    assert [(name, attempt) for name, attempt, _ in events.attempts] == [("Dev", 1), ("Dev", 2)]
    assert events.attempts[0][2] == "soft" and all(o in ("soft", "recycle", "failed") for *_, o in events.attempts)


def test_a_failed_soft_restore_is_simply_retried(make_orchestrator, quick_grace, monkeypatch):
    """No escalation when the soft restore itself failed (e.g. the device is still off)."""
    orchestrator = make_orchestrator(health_check_interval_s=0.2)
    device = FakeDevice(device_name="Dev", rate_hz=100, stall_after=10, fail=["restore"])
    asked = restore_spy(orchestrator, monkeypatch)

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: len(asked) >= 2, timeout=15)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert asked[:2] == [False, False]


def test_partial_start_failure_stops_the_devices_that_started(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    ok = FakeDevice(device_name="Ok")
    bad = FakeDevice(device_name="Bad", fail=["start"])
    still_reading = []

    async def scenario():
        orchestrator.add_device(ok)
        orchestrator.add_device(bad)
        assert await orchestrator.connect_all()
        assert not await orchestrator.start_recording()
        still_reading.append(ok.is_reading())
        assert orchestrator.get_state().value == "connected"
        bad.fail.discard("start")
        assert await orchestrator.start_recording()  # a retry works
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert still_reading == [False]
    assert events.errors == ["Failed to start reading: Bad"]
    assert ok.calls[:3] == ["connect", "start", "stop"]
    assert bad.calls[:3] == ["connect", "start", "start"]  # never started: not stopped


def test_failed_stop_after_a_failed_start_is_an_error(make_orchestrator):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)

    async def scenario():
        orchestrator.add_device(FakeDevice(device_name="Stuck", fail=["stop"]))
        orchestrator.add_device(FakeDevice(device_name="Bad", fail=["start"]))
        assert await orchestrator.connect_all()
        assert not await orchestrator.start_recording()
        assert orchestrator.get_state().value == "error"

    run(orchestrator, scenario)
    assert events.errors == ["Failed to start reading: Bad", "Could not stop Stuck after the failed start"]


def test_unwritable_output_folder_rolls_back(make_orchestrator, tmp_path):
    not_a_folder = tmp_path / "file.txt"
    not_a_folder.write_text("x")
    orchestrator = make_orchestrator(output_dir=str(not_a_folder))
    events = Events(orchestrator)
    device = FakeDevice(device_name="Dev")

    async def scenario():
        orchestrator.add_device(device)
        assert await orchestrator.connect_all()
        assert not await orchestrator.start_recording()
        assert orchestrator.get_state().value == "connected"

    run(orchestrator, scenario)
    assert events.errors == ["Failed to start recording"]
    assert device.calls[:3] == ["connect", "start", "stop"] and not device.is_reading()


def test_progress_tells_each_device_step(make_orchestrator):
    """Per-device steps reach on_progress with details, for the GUI's progress panel."""
    orchestrator = make_orchestrator()
    progress = []
    orchestrator.set_callbacks(on_progress=lambda message, details: progress.append((message, details)))

    async def scenario():
        assert orchestrator.add_device(FakeDevice(device_name="F1"))
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        assert await orchestrator.stop_recording()
        assert await orchestrator.disconnect_all()

    run(orchestrator, scenario)
    steps = [(d["step"], d["status"]) for _, d in progress if d.get("device") == "F1"]
    assert steps == [(step, status) for step in ("connect", "start", "stop", "disconnect")
                     for status in ("started", "done")]
    assert ("F1: connect started", {"device": "F1", "step": "connect", "status": "started"}) in progress


def test_stop_builds_the_hdf5_file_after_the_devices_stop(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator(output_format="hdf5")
    events = Events(orchestrator)
    details = []
    orchestrator.set_callbacks(on_progress=lambda message, info: details.append((message, dict(info))))

    async def scenario():
        assert orchestrator.add_device(FakeDevice(device_name="F1", rate_hz=100))
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording(session_info={"preset": "Lab"})
        await asyncio.sleep(0.5)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    files = list((tmp_path / "recordings").iterdir())
    assert [p.suffix for p in files] == [".h5"]
    building = [info for message, info in details if message == "Building the HDF5 file"]
    assert building[0]["status"] == "started" and building[-1] == {"step": "output", "status": "done", "fraction": 1.0}
    assert events.errors == [] and "connected" in events.states


def test_a_failed_hdf5_build_is_reported_and_keeps_the_xdf(make_orchestrator, tmp_path, monkeypatch):
    from src.recording_io import hdf5
    orchestrator = make_orchestrator(output_format="hdf5")
    events = Events(orchestrator)
    monkeypatch.setattr(hdf5, "_write", lambda *args: (_ for _ in ()).throw(OSError("disk full")))

    async def scenario():
        assert orchestrator.add_device(FakeDevice(device_name="F1", rate_hz=100))
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        await asyncio.sleep(0.3)
        assert await orchestrator.stop_recording()  # the recording itself is fine

    run(orchestrator, scenario)
    assert [p.suffix for p in (tmp_path / "recordings").iterdir()] == [".xdf"]
    assert any("kept as an XDF file" in error for error in events.errors)
