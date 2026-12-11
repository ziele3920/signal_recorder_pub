import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional, Tuple

from src.backend.devices_controller import DevicesController

logger = logging.getLogger(__name__)


# Health is tracked per stream, keyed by (device_name, stream_name).
StreamKey = Tuple[str, str]


@dataclass
class _StreamState:
    timeout_s: float  # no samples for this long = stalled
    rate_hz: float  # nominal; 0 = unknown (no rate check)
    count: int  # sample count at the last check
    last_change: float  # time.monotonic() the count last changed (or monitoring started)
    has_data: bool = False  # a sample arrived since monitoring started
    healthy: bool = True
    rate_window_start: float = 0.0
    rate_window_count: int = 0
    rate_low: bool = False


class DeviceHealthMonitor:
    """Watches every stream's sample counter on one background thread.

    Marker streams (``DeviceStream.MARKERS``) are not watched. A stream is
    **stalled** when its counter has not changed for its timeout:
    its device's health check interval (``device.health_check_interval_s``, a
    device setting; else ``check_interval_s``), but at least
    ``MIN_SAMPLE_PERIODS`` sample periods, so a slow stream isn't flagged
    between two samples. Until its first sample after monitoring starts, a
    stream gets at least ``STARTUP_GRACE_S``. It **recovers** with its next
    sample.

    A stream that delivers less than ``RATE_LOW`` of its nominal rate over a
    window of at least ``RATE_WINDOW_MIN_S`` and ``RATE_WINDOW_SAMPLES`` sample
    periods is reported **slow**, and back to normal at ``RATE_OK``; this is
    reported only, the device is not reconnected.
    """

    MIN_SAMPLE_PERIODS = 3
    STARTUP_GRACE_S = 10.0
    RATE_WINDOW_MIN_S = 10.0
    RATE_WINDOW_SAMPLES = 20
    RATE_LOW = 0.5
    RATE_OK = 0.8
    MAX_TICK_S = 0.5

    def __init__(self, devices_controller: DevicesController, check_interval_s: float):
        """
        Args:
            devices_controller: Provides the reading devices.
            check_interval_s: Health check interval of devices without their own.
        """
        self.devices_controller: DevicesController = devices_controller
        self.check_interval_s: float = check_interval_s
        self.monitoring: bool = False
        self._monitor_thread: Optional[threading.Thread] = None
        # Set to stop: the loop waits on it between checks, so stopping is
        # immediate instead of waiting out the rest of an interval.
        self._stop_event = threading.Event()
        self._streams: Dict[StreamKey, _StreamState] = {}
        self._lock = threading.Lock()
        self._on_stream_stalled: Optional[Callable] = None
        self._on_stream_recovered: Optional[Callable] = None
        self._on_rate_low: Optional[Callable] = None
        self._on_rate_ok: Optional[Callable] = None

    def set_callbacks(
        self,
        on_device_stalled: Callable = None,
        on_device_recovered: Callable = None,
        on_rate_low: Callable = None,
        on_rate_ok: Callable = None,
    ):
        """Set callback functions for stream health events.

        Args:
            on_device_stalled: Called with (device_name, stream_name) when a stream stalls
            on_device_recovered: Called with (device_name, stream_name) when a stream resumes
            on_rate_low: Called with (device_name, stream_name, measured_hz, nominal_hz)
                when a stream delivers too few samples
            on_rate_ok: Called with the same arguments when its rate is back to normal
        """
        self._on_stream_stalled = on_device_stalled
        self._on_stream_recovered = on_device_recovered
        self._on_rate_low = on_rate_low
        self._on_rate_ok = on_rate_ok

    def start_monitoring(self):
        """Start monitoring stream health."""
        if self.monitoring:
            logger.warning("Health monitoring already running")
            return

        now = time.monotonic()
        with self._lock:
            self._streams.clear()
            for device in self.devices_controller.get_reading_devices():
                for stream in self._monitored(device):
                    self._streams[(device.device_name, stream.name)] = self._new_state(device, stream, now)
            timeouts = {key: state.timeout_s for key, state in self._streams.items()}

        self._stop_event.clear()
        self.monitoring = True
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop, daemon=True, name="HealthMonitor"
        )
        self._monitor_thread.start()
        logger.info(
            "Started health monitoring for %d streams (stall timeouts: %s)",
            len(timeouts),
            ", ".join(f"{d}/{s} {t:g} s" for (d, s), t in timeouts.items()) or "none",
        )

    def stop_monitoring(self):
        """Stop monitoring stream health."""
        if not self.monitoring:
            return

        logger.info("Stopping health monitoring...")
        self.monitoring = False
        self._stop_event.set()
        if self._monitor_thread:
            self._monitor_thread.join(timeout=self.MAX_TICK_S + 1.0)
        logger.info("Health monitoring stopped")

    def _monitor_loop(self):
        """Background monitoring loop."""
        while not self._stop_event.wait(self._tick_s()):
            # Never let an exception kill the monitor thread; if it died, stalls
            # would silently stop being detected.
            try:
                self._check_all_streams()
            except Exception:
                logger.exception("Health check iteration failed")

    def _tick_s(self) -> float:
        """Time between checks: a quarter of the shortest stall timeout, at most MAX_TICK_S."""
        with self._lock:
            timeouts = [state.timeout_s for state in self._streams.values()]
        shortest = min(timeouts) if timeouts else self.check_interval_s
        return min(self.MAX_TICK_S, max(0.02, shortest / 4))

    def stream_timeout(self, device, stream) -> float:
        """Seconds a stream may go without samples before it counts as stalled."""
        interval = getattr(device, "health_check_interval_s", None) or self.check_interval_s
        rate = stream.get_sampling_rate()
        floor = self.MIN_SAMPLE_PERIODS / rate if rate > 0 else 0.0
        return max(float(interval), floor)

    def device_stall_timeout(self, device_name: str) -> float:
        """The longest stall timeout of a device's streams (its interval if none known)."""
        with self._lock:
            timeouts = [s.timeout_s for (d, _), s in self._streams.items() if d == device_name]
        return max(timeouts) if timeouts else self.check_interval_s

    @staticmethod
    def _monitored(device) -> list:
        """A device's signal streams: marker streams are silent between events."""
        return [s for s in device.get_streams().values() if not getattr(s, "is_marker_stream", False)]

    def _new_state(self, device, stream, now: float) -> _StreamState:
        return _StreamState(
            timeout_s=self.stream_timeout(device, stream),
            rate_hz=stream.get_sampling_rate(),
            count=stream.get_sample_count(),
            last_change=now,
        )

    def _check_all_streams(self):
        """Check every stream of every reading device; fire callbacks afterwards."""
        now = time.monotonic()
        events: list[tuple[Callable, tuple]] = []
        with self._lock:
            for device in self.devices_controller.get_reading_devices():
                for stream in self._monitored(device):
                    key = (device.device_name, stream.name)
                    state = self._streams.get(key)
                    if state is None:  # e.g. a stream that appeared after a reconnect
                        self._streams[key] = self._new_state(device, stream, now)
                        continue
                    # The rate may only be known (or change) after a (re)start.
                    state.rate_hz = stream.get_sampling_rate()
                    state.timeout_s = self.stream_timeout(device, stream)
                    events.extend(self._check_stream(key, state, stream.get_sample_count(), now))
        for callback, args in events:
            self._safe_callback(callback, args)

    def _check_stream(self, key: StreamKey, state: _StreamState, count: int, now: float) -> list:
        events = []
        if count != state.count:  # any change, also a counter reset by a restart
            restart_window = count < state.count or not state.has_data or not state.healthy
            state.count = count
            state.last_change = now
            state.has_data = True
            if restart_window:
                state.rate_window_start, state.rate_window_count = now, count
            if not state.healthy:
                state.healthy = True
                if self._on_stream_recovered:
                    events.append((self._on_stream_recovered, key))
        elif state.healthy:
            limit = state.timeout_s if state.has_data else max(state.timeout_s, self.STARTUP_GRACE_S)
            if now - state.last_change >= limit:
                state.healthy = False
                if self._on_stream_stalled:
                    events.append((self._on_stream_stalled, key))
        if state.healthy and state.has_data:
            events.extend(self._check_rate(key, state, now))
        return events

    def _check_rate(self, key: StreamKey, state: _StreamState, now: float) -> list:
        if state.rate_hz <= 0:
            return []
        window = max(self.RATE_WINDOW_MIN_S, self.RATE_WINDOW_SAMPLES / state.rate_hz)
        elapsed = now - state.rate_window_start
        if elapsed < window:
            return []
        measured = (state.count - state.rate_window_count) / elapsed
        state.rate_window_start, state.rate_window_count = now, state.count
        ratio = measured / state.rate_hz
        if not state.rate_low and ratio < self.RATE_LOW:
            state.rate_low = True
            if self._on_rate_low:
                return [(self._on_rate_low, (*key, measured, state.rate_hz))]
        elif state.rate_low and ratio >= self.RATE_OK:
            state.rate_low = False
            if self._on_rate_ok:
                return [(self._on_rate_ok, (*key, measured, state.rate_hz))]
        return []

    @staticmethod
    def _safe_callback(callback: Callable, args: tuple) -> None:
        """Invoke a health callback without letting it kill the monitor thread.

        ``args`` start with (device_name, stream_name).
        """
        try:
            callback(*args)
        except Exception:
            logger.exception("Health callback failed for %s/%s", args[0], args[1])

    def get_stream_status(self, device_name: str, stream_name: str) -> Optional[bool]:
        """Get health status for a specific stream.

        Returns:
            True if healthy, False if stalled, None if stream not found
        """
        with self._lock:
            state = self._streams.get((device_name, stream_name))
            return None if state is None else state.healthy

    def get_all_status(self) -> Dict[StreamKey, bool]:
        """Get health status for all streams.

        Returns:
            Dict mapping (device_name, stream_name) to health status
        """
        with self._lock:
            return {key: state.healthy for key, state in self._streams.items()}

    def get_sample_count(self, device_name: str, stream_name: str) -> Optional[int]:
        """Get the sample count seen at the last check for a stream.

        Returns:
            Sample count or None if stream not found
        """
        with self._lock:
            state = self._streams.get((device_name, stream_name))
            return None if state is None else state.count

    def print_status_report(self):
        """Log a formatted health status report."""
        lines = ["Stream Health Status Report"]
        with self._lock:
            for (device_name, stream_name), state in self._streams.items():
                status_text = "Healthy" if state.healthy else "STALLED"
                if state.healthy and state.rate_low:
                    status_text = "SLOW"
                lines.append(
                    f"  {device_name}/{stream_name}: {status_text} "
                    f"(samples={state.count}, stall timeout {state.timeout_s:g} s)"
                )
        logger.info("\n".join(lines))
