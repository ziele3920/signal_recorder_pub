"""DeviceHealthMonitor: stalls per device interval and stream rate, startup grace, rate drops."""

import threading
import time

from src.backend.device_health_monitor import DeviceHealthMonitor
from src.plugins.devices.base_device import DeviceStream
from tests.helpers import wait_until


class Feeder:
    """Keeps a stream's sample counter at ``rate_hz`` x elapsed time while ``on`` is set."""

    def __init__(self, stream, rate_hz=100.0):
        self.stream = stream
        self.rate_hz = rate_hz
        self.on = threading.Event()
        self.on.set()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        due, last = 0.0, time.monotonic()
        while not self._stop.wait(0.005):
            now = time.monotonic()
            if self.on.is_set():
                due += self.rate_hz * (now - last)
                whole = int(due)
                if whole:
                    self.stream.increment_sample_count(whole)
                    due -= whole
            last = now

    def close(self):
        self._stop.set()
        self._thread.join()


class Device:
    def __init__(self, name, *streams, interval=None):
        self.device_name = name
        self._streams = {stream.name: stream for stream in streams}
        self.health_check_interval_s = interval  # the device setting

    def get_streams(self):
        return self._streams


class Controller:
    def __init__(self, *devices):
        self.devices = devices

    def get_reading_devices(self):
        return list(self.devices)


class Recorder:
    def __init__(self, monitor):
        self.events = []
        self.times = {}
        self.started = time.monotonic()
        monitor.set_callbacks(
            on_device_stalled=lambda d, s: self._add("stalled", d, s),
            on_device_recovered=lambda d, s: self._add("recovered", d, s),
            on_rate_low=lambda d, s, measured, nominal: self._add("rate_low", d, s, measured / nominal),
            on_rate_ok=lambda d, s, measured, nominal: self._add("rate_ok", d, s, measured / nominal),
        )

    def _add(self, *event):
        self.events.append(event)
        self.times.setdefault(event, time.monotonic() - self.started)


def monitored(*devices, interval=0.1):
    monitor = DeviceHealthMonitor(Controller(*devices), check_interval_s=interval)
    return monitor, Recorder(monitor)


def test_stall_and_recovery_are_reported_once_each():
    stream = DeviceStream("DATA")
    feeder = Feeder(stream)
    monitor, recorder = monitored(Device("Dev", stream))
    try:
        monitor.start_monitoring()
        assert not wait_until(lambda: recorder.events, timeout=0.4)  # healthy: nothing reported
        feeder.on.clear()
        assert wait_until(lambda: recorder.events == [("stalled", "Dev", "DATA")], timeout=2)
        assert monitor.get_all_status() == {("Dev", "DATA"): False}
        assert not wait_until(lambda: len(recorder.events) > 1, timeout=0.4)  # no repeated stall
        feeder.on.set()
        assert wait_until(lambda: recorder.events[-1] == ("recovered", "Dev", "DATA"), timeout=2)
        assert monitor.get_stream_status("Dev", "DATA") is True
        assert len(recorder.events) == 2
    finally:
        monitor.stop_monitoring()
        feeder.close()


def test_stopping_does_not_wait_for_the_check_interval():
    stream = DeviceStream("DATA")
    monitor = DeviceHealthMonitor(Controller(Device("Dev", stream)), check_interval_s=5.0)
    monitor.start_monitoring()
    time.sleep(0.1)  # the monitor is waiting for its next check
    started = time.monotonic()
    monitor.stop_monitoring()
    assert time.monotonic() - started < 0.5  # not up to 5 s
    assert not monitor._monitor_thread.is_alive()


def test_a_failing_callback_does_not_stop_monitoring():
    stream = DeviceStream("DATA")
    feeder = Feeder(stream)
    monitor = DeviceHealthMonitor(Controller(Device("Dev", stream)), check_interval_s=0.1)
    recovered = []

    def broken(device, stream_name):
        raise RuntimeError("callback bug")

    monitor.set_callbacks(on_device_stalled=broken, on_device_recovered=lambda d, s: recovered.append(d))
    try:
        monitor.start_monitoring()
        time.sleep(0.2)  # data seen: no startup grace
        feeder.on.clear()
        assert wait_until(lambda: monitor.get_stream_status("Dev", "DATA") is False, timeout=2)
        feeder.on.set()
        assert wait_until(lambda: recovered == ["Dev"], timeout=2)
    finally:
        monitor.stop_monitoring()
        feeder.close()


def test_each_device_uses_its_own_interval():
    quick, slow = DeviceStream("DATA"), DeviceStream("DATA")
    feeders = [Feeder(quick), Feeder(slow)]
    monitor, recorder = monitored(Device("Quick", quick, interval=0.2), Device("Patient", slow, interval=1.0))
    try:
        monitor.start_monitoring()
        time.sleep(0.2)
        stopped = time.monotonic() - recorder.started
        for feeder in feeders:
            feeder.on.clear()
        assert wait_until(lambda: len(recorder.events) == 2, timeout=3)
        assert [e[1] for e in recorder.events] == ["Quick", "Patient"]
        # The last sample came up to ~15 ms before the feeders stopped.
        assert 0.18 <= recorder.times[("stalled", "Quick", "DATA")] - stopped < 0.5
        assert 0.98 <= recorder.times[("stalled", "Patient", "DATA")] - stopped < 1.4
        assert monitor.device_stall_timeout("Quick") == 0.2
        assert monitor.device_stall_timeout("Patient") == 1.0
        assert monitor.device_stall_timeout("Unknown") == 0.1  # the default
    finally:
        monitor.stop_monitoring()
        for feeder in feeders:
            feeder.close()


def test_a_slow_stream_gets_three_sample_periods():
    stream = DeviceStream("TEMP", sampling_rate=4.0)  # a sample every 0.25 s
    feeder = Feeder(stream, rate_hz=4.0)
    monitor, recorder = monitored(Device("Dev", stream, interval=0.1))
    try:
        monitor.start_monitoring()
        assert not wait_until(lambda: recorder.events, timeout=1.0)  # 0.1 s alone would flag it
        stopped = time.monotonic() - recorder.started
        feeder.on.clear()
        assert wait_until(lambda: recorder.events == [("stalled", "Dev", "TEMP")], timeout=2)
        # 3 periods (0.75 s) after the last sample, which came up to 0.25 s before the stop;
        # the monitor sees the sample, and then the stall, at its next check (every 0.19 s).
        assert 0.45 <= recorder.times[("stalled", "Dev", "TEMP")] - stopped < 1.2
    finally:
        monitor.stop_monitoring()
        feeder.close()


def test_a_stream_gets_a_grace_period_until_its_first_sample():
    stream = DeviceStream("DATA")
    monitor, recorder = monitored(Device("Dev", stream))
    monitor.STARTUP_GRACE_S = 0.6
    try:
        monitor.start_monitoring()
        assert not wait_until(lambda: recorder.events, timeout=0.45)  # 0.1 s interval, but no data yet
        assert wait_until(lambda: recorder.events == [("stalled", "Dev", "DATA")], timeout=1)
    finally:
        monitor.stop_monitoring()


def test_a_counter_reset_counts_as_data():
    stream = DeviceStream("DATA")
    feeder = Feeder(stream)
    monitor, recorder = monitored(Device("Dev", stream))
    try:
        monitor.start_monitoring()
        for _ in range(5):
            time.sleep(0.1)
            stream.reset_sample_count()  # e.g. an in-process device restarted
        assert recorder.events == []
    finally:
        monitor.stop_monitoring()
        feeder.close()


def test_rate_drops_are_reported_without_a_stall():
    stream = DeviceStream("DATA", sampling_rate=200.0)
    feeder = Feeder(stream, rate_hz=200.0)
    monitor, recorder = monitored(Device("Dev", stream))
    monitor.RATE_WINDOW_MIN_S = 0.3
    try:
        monitor.start_monitoring()
        assert not wait_until(lambda: recorder.events, timeout=0.8)  # full rate: nothing
        feeder.rate_hz = 60.0  # 30 %
        assert wait_until(lambda: recorder.events, timeout=2)
        ((kind, device, name, ratio),) = recorder.events
        # The first slow window may still include some full-rate time.
        assert (kind, device, name) == ("rate_low", "Dev", "DATA") and 0.25 < ratio < 0.5
        assert monitor.get_stream_status("Dev", "DATA") is True  # still flowing: not stalled
        assert not wait_until(lambda: len(recorder.events) > 1, timeout=0.8)  # reported once
        feeder.rate_hz = 200.0
        assert wait_until(lambda: len(recorder.events) == 2, timeout=2)
        assert recorder.events[1][:3] == ("rate_ok", "Dev", "DATA") and recorder.events[1][3] >= 0.8
    finally:
        monitor.stop_monitoring()
        feeder.close()


def test_marker_streams_are_not_watched():
    data, markers = DeviceStream("DATA"), DeviceStream("MARKERS", ["marker"], kind=DeviceStream.MARKERS)
    feeder = Feeder(data)
    monitor, recorder = monitored(Device("Dev", data, markers))
    try:
        monitor.start_monitoring()
        assert not wait_until(lambda: recorder.events, timeout=0.6)  # silent markers: not stalled
        assert monitor.get_all_status() == {("Dev", "DATA"): True}
    finally:
        monitor.stop_monitoring()
        feeder.close()
