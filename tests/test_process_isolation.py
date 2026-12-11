"""Devices in worker processes (DeviceProxy / DeviceHost): data path, failures, restore."""

import asyncio
import json
import sys
import time

import psutil
import pytest

from src.backend.device_ipc import DeviceSpec
from tests.helpers import Events, LoopWatch, async_wait_until, fake_spec, read_csv, sim_spec, wait_until

pytestmark = [pytest.mark.slow, pytest.mark.timeout(90)]


def run(orchestrator, scenario):
    async def main():
        try:
            await scenario()
        finally:
            await orchestrator.shutdown()

    asyncio.run(main())


def data_rows(tmp_path, device):
    (path,) = (tmp_path / "recordings").glob(f"recording_*_{device}_DATA.csv")
    return read_csv(path)


@pytest.mark.parametrize(
    "producer",
    # The health check interval is a device setting the app keeps, not a plugin argument.
    [{"rate_hz": 200}, {"rate_hz": 5000, "block_size": 50, "health_check_interval_s": 2.0}],
    ids=["single-samples", "blocks"],
)
def test_worker_session_keeps_every_sample(make_orchestrator, tmp_path, producer):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    state = {}

    async def scenario():
        assert orchestrator.add_device_spec(fake_spec("W", **producer))
        assert await orchestrator.connect_all()
        proxy = orchestrator.devices_ctrl.devices[0]
        assert proxy.worker_alive()
        assert proxy.health_check_interval_s == producer.get("health_check_interval_s")
        assert await orchestrator.start_recording()
        await asyncio.sleep(1.0)
        assert await orchestrator.stop_recording()
        assert await orchestrator.disconnect_all()
        state["worker_after_disconnect"] = proxy.worker_alive()

    run(orchestrator, scenario)
    assert events.errors == []
    assert state["worker_after_disconnect"] is False
    header, rows = data_rows(tmp_path, "W")
    assert header == ["timestamp", "ch0", "ch1"]
    counters = [row[1] for row in rows]
    assert len(counters) > 100 and counters[0] == 0
    assert all(b - a == 1 for a, b in zip(counters, counters[1:]))  # nothing lost or doubled
    assert all(row[2] == row[1] + 1 for row in rows)  # channels stay in their columns

    (manifest_path,) = (tmp_path / "recordings").glob("recording_*_session.json")
    (entry,) = json.loads(manifest_path.read_text(encoding="utf-8"))["devices"]
    assert entry["plugin"] == {"directory": "tests.fakes.fake_device", "class": "FakeDevice"}
    assert entry["settings"] == producer
    # Reported by the plugin inside the worker process:
    assert entry["info"] == {"manufacturer": "Test", "model": "Fake", "serial_number": "FAKE-W"}
    assert entry["streams"][0]["rows_written"] == len(rows)


def test_worker_connect_failure_is_undone(make_orchestrator, caplog):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)

    async def scenario():
        assert orchestrator.add_device_spec(fake_spec("Ok"))
        assert orchestrator.add_device_spec(fake_spec("W", fail=["connect"]))
        orchestrator.add_device_spec(DeviceSpec("tests.fakes.nope", "Nope", "Missing"))
        assert not await orchestrator.connect_all()
        assert orchestrator.get_state().value == "idle"
        # Every worker ended, also of the device that did connect.
        assert not any(d.worker_alive() for d in orchestrator.devices_ctrl.devices)

    run(orchestrator, scenario)
    assert len(events.errors) == 1
    assert events.errors[0].startswith("Failed to connect devices:")
    assert "W" in events.errors[0] and "Missing" in events.errors[0] and "Ok" not in events.errors[0]
    # Undoing the connect of a plugin that was never built is not an error.
    assert not [r for r in caplog.records if "RPC disconnect failed" in r.getMessage()]


def test_stall_is_fixed_in_the_same_worker(make_orchestrator):
    orchestrator = make_orchestrator(health_check_interval_s=0.3)
    events = Events(orchestrator)
    pids = []

    async def scenario():
        orchestrator.add_device_spec(fake_spec("W", rate_hz=100, stall_after=40))
        assert await orchestrator.connect_all()
        proxy = orchestrator.devices_ctrl.devices[0]
        pids.append(proxy._proc.pid)
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: events.restore_succeeded == ["W"], timeout=20)
        assert await async_wait_until(lambda: ("W", "DATA") in events.recovered, timeout=10)
        pids.append(proxy._proc.pid)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert events.stalled == [("W", "DATA")]
    assert pids[0] == pids[1]  # soft restore: no new process


def test_a_worker_that_says_restored_but_sends_nothing_is_restarted(make_orchestrator, tmp_path):
    """A driver stuck in a bad state: the soft restore reports success, but no data comes."""
    orchestrator = make_orchestrator(health_check_interval_s=0.3)
    events = Events(orchestrator)
    marker = tmp_path / "stalled-once"
    calls = tmp_path / "calls.txt"
    pids = []

    async def scenario():
        orchestrator.add_device_spec(fake_spec(
            "W", rate_hz=100, stall_after=30, stall_marker=str(marker),
            restore_fixes_stall=False, calls_file=str(calls)))
        assert await orchestrator.connect_all()
        proxy = orchestrator.devices_ctrl.devices[0]
        pids.append(proxy._proc.pid)
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: events.restore_succeeded == ["W"], timeout=40)
        pids.append(proxy._proc.pid)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert marker.exists() and pids[0] != pids[1]  # a fresh worker brought the data back
    recorded = calls.read_text(encoding="utf-8").split()
    assert recorded[:3] == ["connect", "start", "restore"]  # first the soft restore…
    assert recorded[3:5] == ["connect", "start"]  # …then the new worker's session replay


def test_crashed_worker_is_recycled(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator(health_check_interval_s=0.3)
    events = Events(orchestrator)
    marker = tmp_path / "crashed-once"
    pids = []

    async def scenario():
        orchestrator.add_device_spec(fake_spec("W", rate_hz=100, crash_after=40, crash_marker=str(marker)))
        assert await orchestrator.connect_all()
        proxy = orchestrator.devices_ctrl.devices[0]
        pids.append(proxy._proc.pid)
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: events.restore_succeeded == ["W"], timeout=40)
        pids.append(proxy._proc.pid)
        await asyncio.sleep(0.5)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert marker.exists() and pids[0] != pids[1]
    counters = [row[1] for row in data_rows(tmp_path, "W")[1]]
    restarts = [i for i, (a, b) in enumerate(zip(counters, counters[1:])) if b < a]
    assert len(restarts) == 1  # the new worker starts counting again: data after the crash


def test_device_messages_come_from_the_worker_once(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator(health_check_interval_s=0.3)
    events = Events(orchestrator)
    marker = tmp_path / "crashed-once"

    async def scenario():
        orchestrator.add_device_spec(fake_spec(
            "W", rate_hz=100, crash_after=40, crash_marker=str(marker), notice_on_connect="hello from the worker"))
        assert await orchestrator.connect_all()
        assert events.notices == [("W", "hello from the worker")]
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: events.restore_succeeded == ["W"], timeout=40)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert marker.exists()  # the new worker connected and said it again...
    assert events.notices == [("W", "hello from the worker")]  # ...but it was shown once


def test_a_marker_stream_works_from_a_worker(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    state = {}

    async def scenario():
        orchestrator.add_device_spec(fake_spec("W", rate_hz=100, marker_period_s=0.2))
        assert await orchestrator.connect_all()
        state["kind"] = orchestrator.devices_ctrl.devices[0].get_stream("MARKERS").kind
        assert await orchestrator.start_recording(marker_names={2: "two"})
        assert await async_wait_until(lambda: len(events.markers) >= 3, timeout=10)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert state["kind"] == "markers"  # the kind crossed the process boundary
    assert events.markers[:3] == [("W", "MARKERS", 1, "1"), ("W", "MARKERS", 2, "two"), ("W", "MARKERS", 3, "3")]
    (markers_csv,) = (tmp_path / "recordings").glob("recording_*_markers.csv")
    assert ",device_marker,2,two" in markers_csv.read_text(encoding="utf-8")
    assert sorted(p.name.split("_", 3)[3] for p in (tmp_path / "recordings").iterdir()) == [
        "W_DATA.csv", "markers.csv", "session.json"]


def test_a_missing_berry_oximeter_fails_cleanly_in_its_worker(make_orchestrator, caplog):
    """A real Bluetooth scan in a device worker; no oximeter is named "nonexistent-oximeter"."""
    orchestrator = make_orchestrator()
    events = Events(orchestrator)

    async def scenario():
        assert orchestrator.add_device_spec(DeviceSpec(
            "berry_bm1000c", "BerryBM1000C", "Berry", {"device": "nonexistent-oximeter", "scan_timeout_s": 1.0},
            ["PPG", "VITALS"]))
        assert not await orchestrator.connect_all()

    run(orchestrator, scenario)
    assert orchestrator.get_state().value == "idle" and events.errors
    assert "[Berry] Connection failed:" in caplog.text  # e.g. not found, or no Bluetooth adapter


def test_the_battery_level_comes_from_the_worker(make_orchestrator):
    orchestrator = make_orchestrator()
    state = {}

    async def scenario():
        orchestrator.add_device_spec(fake_spec("W", battery_percent=55))
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()

        def battery():
            return orchestrator.get_devices_status()["devices"][0]["battery"]

        assert await async_wait_until(lambda: battery() is not None, timeout=5)
        state["battery"] = battery()
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert state["battery"] == {"percent": 55.0}


def test_stop_while_a_crashed_worker_is_being_replaced(make_orchestrator, tmp_path):
    """Stop pressed during the recycle: nothing streams afterwards, no worker is left."""
    orchestrator = make_orchestrator(health_check_interval_s=0.3)
    events = Events(orchestrator)
    marker = tmp_path / "crashed-once"
    state = {}

    async def scenario():
        # Every connect takes 2 s, so the replacement worker is still connecting at Stop.
        orchestrator.add_device_spec(fake_spec(
            "W", rate_hz=100, crash_after=30, crash_marker=str(marker), delay_s={"connect": 2.0}))
        assert await orchestrator.connect_all()
        proxy = orchestrator.devices_ctrl.devices[0]
        first_pid = proxy._proc.pid
        assert await orchestrator.start_recording()
        assert await async_wait_until(
            lambda: proxy._proc is not None and proxy._proc.pid != first_pid, timeout=20)
        await asyncio.sleep(0.5)  # the new worker is connecting
        assert await orchestrator.stop_recording()
        state["after_stop"] = orchestrator.get_state().value
        count = proxy.streams["DATA"].get_sample_count()
        await asyncio.sleep(3.0)  # the cancelled recycle would have started it by now
        state["new_samples"] = proxy.streams["DATA"].get_sample_count() - count
        state["reading"] = proxy.is_reading()
        assert await orchestrator.disconnect_all()
        state["workers"] = proxy.worker_alive()

    run(orchestrator, scenario)
    assert state == {"after_stop": "connected", "new_samples": 0, "reading": False, "workers": False}
    assert not [e for e in events.errors if "stopped receiving" not in e and not e.startswith("Restore")]
    assert events.restore_succeeded == []


def calls_in(path):
    return path.read_text(encoding="utf-8").split() if path.exists() else []


def test_a_hung_connect_ends_the_worker_at_its_deadline(make_orchestrator, caplog):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)
    timing = {}

    async def scenario():
        orchestrator.add_device_spec(fake_spec("W", delay_s={"connect": 30.0}, call_timeouts_s={"connect": 2.0}))
        started = asyncio.get_running_loop().time()
        assert not await orchestrator.connect_all()
        timing["seconds"] = asyncio.get_running_loop().time() - started
        timing["worker"] = orchestrator.devices_ctrl.devices[0].worker_alive()
        assert orchestrator.get_state().value == "idle"

    run(orchestrator, scenario)
    assert timing["seconds"] < 8.0 and timing["worker"] is False  # not 30 s
    assert events.errors[0] == "Failed to connect devices: W"
    assert "connect did not finish within 2 s; ending the device worker" in caplog.text


def test_cancel_during_a_long_connect_is_immediate(make_orchestrator, tmp_path):
    """Cancel in the start-up dialog while e.g. CortiView searches a headset for a minute."""
    orchestrator = make_orchestrator()
    calls = tmp_path / "calls.txt"
    timing = {}

    async def scenario():
        orchestrator.add_device_spec(fake_spec("W", delay_s={"connect": 30.0}, calls_file=str(calls)))
        connecting = asyncio.create_task(orchestrator.connect_all())
        assert await async_wait_until(lambda: "connect" in calls_in(calls), timeout=15)
        started = asyncio.get_running_loop().time()
        connecting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await connecting
        assert await orchestrator.disconnect_all()
        timing["seconds"] = asyncio.get_running_loop().time() - started
        timing["worker"] = orchestrator.devices_ctrl.devices[0].worker_alive()

    run(orchestrator, scenario)
    assert timing["seconds"] < 3.0 and timing["worker"] is False


def test_stop_during_a_long_reconnect_call_is_immediate(make_orchestrator, tmp_path):
    """Stop while the worker is busy restoring (the M2 limitation): no waiting for the call."""
    orchestrator = make_orchestrator(health_check_interval_s=0.3)
    events = Events(orchestrator)
    calls = tmp_path / "calls.txt"
    timing = {}

    async def scenario():
        orchestrator.add_device_spec(fake_spec(
            "W", rate_hz=100, stall_after=20, delay_s={"restore": 30.0}, calls_file=str(calls)))
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: "restore" in calls_in(calls), timeout=15)
        started = asyncio.get_running_loop().time()
        assert await orchestrator.stop_recording()
        timing["seconds"] = asyncio.get_running_loop().time() - started
        timing["state"] = orchestrator.get_state().value
        timing["worker"] = orchestrator.devices_ctrl.devices[0].worker_alive()

    run(orchestrator, scenario)
    assert timing["seconds"] < 3.0  # not 30 s
    assert timing["state"] == "connected"
    assert timing["worker"] is False  # the abandoned call ended it
    assert not [e for e in events.errors if "stopped receiving" not in e and not e.startswith("Restore")]


def test_dispose_lets_a_connected_plugin_disconnect(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator()
    calls = tmp_path / "calls.txt"
    state = {}

    async def scenario():
        orchestrator.add_device_spec(fake_spec("W", calls_file=str(calls)))
        assert await orchestrator.connect_all()
        orchestrator.dispose()  # e.g. the app closing while devices are connected
        state["worker"] = orchestrator.devices_ctrl.devices[0].worker_alive()

    run(orchestrator, scenario)
    assert calls_in(calls) == ["connect", "disconnect"]  # the plugin released the device
    assert state["worker"] is False


def test_closing_with_stuck_workers_keeps_the_event_loop_responsive(make_orchestrator):
    """Two stuck plugins at close: one shared grace period, and the GUI never freezes."""
    from src.backend.device_proxy import DeviceProxy

    orchestrator = make_orchestrator()
    measured = {}

    async def scenario():
        for name in ("W1", "W2"):
            orchestrator.add_device_spec(fake_spec(name, delay_s={"disconnect": 30.0}))
        assert await orchestrator.connect_all()
        started = time.monotonic()
        async with LoopWatch() as watch:
            await orchestrator.dispose_async()
        measured["seconds"] = time.monotonic() - started
        measured["blocked"] = watch.longest_block
        measured["workers"] = [d.worker_alive() for d in orchestrator.devices_ctrl.devices]

    run(orchestrator, scenario)
    assert measured["blocked"] < 0.3
    assert measured["seconds"] < DeviceProxy.SHUTDOWN_GRACE_S + 2.0  # in parallel, not 2 x 3 s
    assert measured["workers"] == [False, False]


def test_disconnecting_workers_keeps_the_event_loop_responsive(make_orchestrator):
    orchestrator = make_orchestrator()
    measured = {}

    async def scenario():
        for name in ("W1", "W2", "W3"):
            orchestrator.add_device_spec(fake_spec(name, rate_hz=200))
        assert await orchestrator.connect_all()
        assert await orchestrator.start_recording()
        await asyncio.sleep(0.5)
        async with LoopWatch() as watch:
            assert await orchestrator.stop_recording()
            assert await orchestrator.disconnect_all()
        measured["blocked"] = watch.longest_block

    run(orchestrator, scenario)
    assert measured["blocked"] < 0.3, measured


def test_dispose_does_not_wait_long_for_a_stuck_plugin(make_orchestrator):
    from src.backend.device_proxy import DeviceProxy

    orchestrator = make_orchestrator()
    timing = {}

    async def scenario():
        orchestrator.add_device_spec(fake_spec("W", delay_s={"disconnect": 30.0}))
        assert await orchestrator.connect_all()
        started = time.monotonic()
        orchestrator.dispose()
        timing["seconds"] = time.monotonic() - started
        timing["worker"] = orchestrator.devices_ctrl.devices[0].worker_alive()

    run(orchestrator, scenario)
    assert timing["seconds"] < DeviceProxy.SHUTDOWN_GRACE_S + 3.0 and timing["worker"] is False


def helper_trees(pid_file):
    """The helper processes a FakeDevice started (each with its own children), by connect."""
    trees = []
    for line in pid_file.read_text().split():
        try:
            helper = psutil.Process(int(line))
            trees.append([helper, *helper.children(recursive=True)])
        except psutil.NoSuchProcess:
            trees.append([])
    return trees


def running(tree):
    def alive(process):
        try:
            return process.is_running()
        except psutil.NoSuchProcess:
            return False

    return any(alive(p) for p in tree)


@pytest.mark.skipif(sys.platform != "win32", reason="helper clean-up uses Windows Job Objects")
def test_helper_processes_end_with_their_worker(make_orchestrator, tmp_path):
    """A plugin that never stops its helper (like a crashed OpenMuse wrapper) can't leak it."""
    orchestrator = make_orchestrator()
    pid_file = tmp_path / "helpers.txt"
    trees = {}

    async def scenario():
        orchestrator.add_device_spec(fake_spec("W", child_pid_file=str(pid_file)))
        assert await orchestrator.connect_all()
        await asyncio.sleep(0.5)  # let a venv launcher start the real interpreter
        trees["connected"] = helper_trees(pid_file)
        assert await orchestrator.disconnect_all()

    run(orchestrator, scenario)
    (tree,) = trees["connected"]
    assert tree and running(tree) is not None  # it ran while connected
    assert wait_until(lambda: not running(tree), timeout=5)


@pytest.mark.skipif(sys.platform != "win32", reason="helper clean-up uses Windows Job Objects")
def test_helpers_started_during_a_long_call_are_adopted_meanwhile(make_orchestrator, tmp_path):
    """The app dying while a connect still waits (CortiView: up to a minute) must end its helpers."""
    orchestrator = make_orchestrator()
    pid_file = tmp_path / "helpers.txt"
    seen = {}

    async def scenario():
        orchestrator.add_device_spec(fake_spec("W", child_pid_file=str(pid_file), delay_s={"connect": 6.0}))
        connecting = asyncio.create_task(orchestrator.connect_all())
        assert await async_wait_until(lambda: pid_file.exists() and pid_file.read_text().strip(), timeout=15)
        await asyncio.sleep(2.5)  # longer than ADOPT_INTERVAL_S; the connect is still waiting
        (seen["tree"],) = helper_trees(pid_file)
        orchestrator.devices_ctrl.devices[0]._job.kill()  # what Windows does when the app dies
        seen["ended"] = await async_wait_until(lambda: not running(seen["tree"]), timeout=5)
        await connecting  # fails: the worker is gone

    run(orchestrator, scenario)
    assert seen["tree"] and seen["ended"] is True


@pytest.mark.skipif(sys.platform != "win32", reason="helper clean-up uses Windows Job Objects")
def test_helpers_of_a_crashed_worker_end_when_it_is_replaced(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator(health_check_interval_s=0.3)
    events = Events(orchestrator)
    pid_file = tmp_path / "helpers.txt"
    marker = tmp_path / "crashed-once"
    seen = {}

    async def scenario():
        orchestrator.add_device_spec(fake_spec(
            "W", rate_hz=100, crash_after=30, crash_marker=str(marker), child_pid_file=str(pid_file)))
        assert await orchestrator.connect_all()
        await asyncio.sleep(0.5)  # let a venv launcher start the real interpreter
        (seen["first"],) = helper_trees(pid_file)
        assert await orchestrator.start_recording()
        assert await async_wait_until(lambda: marker.exists(), timeout=10)  # the worker crashed
        seen["first_after_crash"] = running(seen["first"])  # orphaned until the recycle
        assert await async_wait_until(lambda: events.restore_succeeded == ["W"], timeout=40)
        seen["first_after_recycle"] = await async_wait_until(lambda: not running(seen["first"]), timeout=5)
        seen["second"] = helper_trees(pid_file)[1]
        seen["second_while_recording"] = running(seen["second"])
        assert await orchestrator.stop_recording()
        assert await orchestrator.disconnect_all()

    run(orchestrator, scenario)
    assert seen["first_after_crash"] is True
    assert seen["first_after_recycle"] is True
    assert seen["second_while_recording"] is True
    assert wait_until(lambda: not running(seen["second"]), timeout=5)


@pytest.mark.xfail(strict=True, reason="todo H2: recycle skips calibration, so the new worker never starts")
def test_crashed_worker_that_needs_calibration_recovers(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator(health_check_interval_s=0.3)
    events = Events(orchestrator)
    marker = tmp_path / "crashed-once"
    recovered = []

    async def scenario():
        orchestrator.add_device_spec(fake_spec(
            "W", rate_hz=100, needs_calibration=True, crash_after=40, crash_marker=str(marker)))
        assert await orchestrator.connect_all(auto_calibrate=True)
        assert await orchestrator.start_recording()
        recovered.append(await async_wait_until(lambda: events.restore_succeeded, timeout=15))

    run(orchestrator, scenario)
    assert recovered == [True]


def test_two_simulators_record_into_separate_files(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator()
    events = Events(orchestrator)

    async def scenario():
        assert orchestrator.add_device_spec(sim_spec("Sim-A"))
        assert orchestrator.add_device_spec(sim_spec("Sim-B"))
        assert await orchestrator.connect_all(auto_calibrate=False)
        assert await orchestrator.start_recording()
        await asyncio.sleep(2.0)
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    assert events.errors == []
    names = sorted(p.name.split("_", 3)[3] for p in (tmp_path / "recordings").iterdir())
    assert names == ["Sim-A_DATA.csv", "Sim-B_DATA.csv", "markers.csv", "session.json"]
    (manifest_path,) = (tmp_path / "recordings").glob("recording_*_session.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = {name: next((tmp_path / "recordings").glob(f"recording_*_{name}_DATA.csv")).name
             for name in ("Sim-A", "Sim-B")}
    assert [(d["name"], [s["file"] for s in d["streams"]]) for d in manifest["devices"]] == [
        ("Sim-A", [files["Sim-A"]]), ("Sim-B", [files["Sim-B"]]),
    ]
    for device in ("Sim-A", "Sim-B"):
        header, rows = data_rows(tmp_path, device)
        assert len(header) == 62 and header[1] == "frame_counter"
        assert 40 < len(rows) < 200  # ~35 Hz for ~2 s, plus what queued before recording began
        timestamps = [row[0] for row in rows]
        assert all(b > a for a, b in zip(timestamps, timestamps[1:]))


def test_a_calibration_file_comes_from_the_worker(make_orchestrator, tmp_path):
    orchestrator = make_orchestrator()

    async def scenario():
        orchestrator.add_device_spec(fake_spec("W", needs_calibration=True, calibration_file="[general]\nok = 1\n"))
        assert await orchestrator.connect_all(auto_calibrate=True)
        assert await orchestrator.start_recording()
        assert await orchestrator.stop_recording()

    run(orchestrator, scenario)
    (path,) = (tmp_path / "recordings").glob("recording_*_W_calib.txt")
    assert path.read_bytes() == b"[general]\nok = 1\n"
    (session,) = (tmp_path / "recordings").glob("recording_*_session.json")
    assert json.loads(session.read_text(encoding="utf-8"))["devices"][0]["calibration_files"] == [path.name]
