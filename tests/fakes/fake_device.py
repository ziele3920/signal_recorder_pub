"""Configurable test double for ``BaseDevice``.

Sample ``k`` carries ``k + i`` on channel ``i``, so tests can spot lost,
duplicated or mixed rows. The device can be told to fail or raise in any
lifecycle call, answer slowly, stall (stop producing until restored) or crash
its process. All settings are plain values, so it also runs inside a device
worker: ``DeviceSpec("tests.fakes.fake_device", "FakeDevice", name, kwargs)``.

``crash_after`` calls ``os._exit``: only use it in a worker process, never in
the test process itself.
"""

import asyncio
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pylsl

from src.plugins.devices.base_device import BaseDevice, DeviceStream
from src.plugins.devices.config_schema import ConfigField


class FakeDevice(BaseDevice):
    AVAILABLE_STREAMS = ("DATA",)
    DESCRIPTION = "A counter for tests."
    SIMULATOR = True

    def __init__(
        self,
        device_name: str = "Fake",
        streams=None,
        rate_hz: float = 100.0,
        channels: int = 2,
        block_size=None,
        needs_calibration: bool = False,
        fail=(),
        raise_on=(),
        delay_s=None,
        stall_after=None,
        stall_marker: str = "",
        restore_fixes_stall: bool = True,
        crash_after=None,
        crash_marker: str = "",
        child_pid_file: str = "",
        calls_file: str = "",
        call_timeouts_s=None,
        notice_on_connect: str = "",
        marker_period_s=None,
        battery_percent=None,
        calibration_file: str = "",
    ):
        """
        Args:
            rate_hz: Samples per second on every stream.
            channels: Channels per stream (``ch0``, ``ch1``, …).
            block_size: Queue this many samples at a time as one ``SampleBlock``
                (``put_samples``, like DT9800); default: one sample dict at a time.
                ``stall_after`` / ``crash_after`` are then checked per block.
            needs_calibration: Refuse to start until calibrated.
            fail: Calls that return False: connect, calibrate, start, stop, disconnect, restore.
            raise_on: Calls that raise RuntimeError (same names).
            delay_s: ``{call: seconds}`` to wait before answering.
            stall_after: Stop producing after this many samples, until ``restore_connection``.
            stall_marker: With ``stall_after``: stall only if this file does not exist yet,
                and create it, so a restarted worker keeps producing.
            restore_fixes_stall: False makes ``restore_connection`` report success
                without producing again (a driver stuck in a bad state).
            crash_after: ``os._exit(3)`` after this many samples (a native driver crash).
            crash_marker: With ``crash_after``: crash only if this file does not exist yet,
                and create it, so the recycled worker does not crash again.
            child_pid_file: On each connect, start a helper process (like the OpenMuse
                streamer) and append its pid to this file. The
                device never stops it, so tests can check who does.
            calls_file: Also append each lifecycle call to this file, so a test can
                see the calls made inside a worker process.
            call_timeouts_s: ``{call: seconds}`` overriding the declared call
                timeouts (see ``call_timeouts``).
            notice_on_connect: A message for the user (``_notify_user``) on every connect.
            marker_period_s: Also have a ``MARKERS`` marker stream that delivers markers
                1, 2, 3, ... this often while reading (like a device's trigger input).
            battery_percent: Report this battery level (``_set_battery``) on connect.
            calibration_file: Text of a calibration file (``calib.txt``) in the calibration report.
        """
        super().__init__(device_name, manufacturer="Test", model="Fake", streams=streams)
        self.requires_calibration = bool(needs_calibration)
        self.rate_hz = float(rate_hz)
        self.block_size = int(block_size) if block_size else None
        self.fail = set(fail)
        self.raise_on = set(raise_on)
        self.delay_s = dict(delay_s or {})
        self.stall_after = stall_after
        self.stall_marker = stall_marker
        self.restore_fixes_stall = bool(restore_fixes_stall)
        self._stall_checked = False
        self.crash_after = crash_after
        self.crash_marker = crash_marker
        self.child_pid_file = child_pid_file
        self.calls_file = calls_file
        self.notice_on_connect = notice_on_connect
        self.battery_percent = battery_percent
        self._calibration_file = calibration_file
        self.calls: list[str] = []

        channel_names = [f"ch{i}" for i in range(int(channels))]
        for name in streams or self.AVAILABLE_STREAMS:
            self._add_stream(name, channel_names, sampling_rate=self.rate_hz)
        self.marker_period_s = float(marker_period_s) if marker_period_s else None
        if self.marker_period_s:
            self._add_stream("MARKERS", ["marker"], kind=DeviceStream.MARKERS)
        self._markers_sent = 0

        self._produced = 0
        self._running = False
        self._thread: threading.Thread | None = None

    @classmethod
    def config_schema(cls):
        return (
            ConfigField("rate_hz", 100.0, help="Samples per second"),
            ConfigField("channels", 2, help="Channels per stream"),
            ConfigField("needs_calibration", False, help="Refuse to start until calibrated"),
            ConfigField("crash_marker", "", help="File that prevents a second crash"),
        )

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        problems = super().validate_config(config)
        rate = config.get("rate_hz", 100.0)
        if isinstance(rate, (int, float)) and rate <= 0:
            problems.append("rate_hz must be positive")
        return problems

    @classmethod
    def call_timeouts(cls, config: dict) -> dict[str, float]:
        timeouts = super().call_timeouts(config)
        timeouts.update(config.get("call_timeouts_s") or {})
        return timeouts

    # ------------------------------------------------------------------
    #  BaseDevice lifecycle
    # ------------------------------------------------------------------

    async def _act(self, call: str) -> bool:
        self.calls.append(call)
        if self.calls_file:
            with open(self.calls_file, "a", encoding="utf-8") as handle:
                handle.write(f"{call}\n")
        delay = float(self.delay_s.get(call, 0.0))
        if delay:
            await asyncio.sleep(delay)
        if call in self.raise_on:
            raise RuntimeError(f"{self.device_name}: {call} failed (injected)")
        return call not in self.fail

    async def connect(self) -> bool:
        if self.child_pid_file:
            # Like a device with helper services: start them first, then (``delay_s``) wait.
            helper = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(120)"],
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            with open(self.child_pid_file, "a", encoding="utf-8") as handle:
                handle.write(f"{helper.pid}\n")
        if self.notice_on_connect:
            self._notify_user(self.notice_on_connect)
        if self.battery_percent is not None:
            self._set_battery(self.battery_percent)
        self._connected = await self._act("connect")
        return self._connected

    async def calibrate(self) -> bool:
        self._is_calibrated = await self._act("calibrate")
        self._calibration_report = {
            "summary": f"{self.device_name} calibrated",
            "columns": ["Channel", "Quality"],
            "rows": [["ch0", "good"]],
        }
        if calibration_file := self._calibration_file:
            self._calibration_report["files"] = {"calib.txt": calibration_file.encode("utf-8")}
        return self._is_calibrated

    async def start_data_reading(self) -> bool:
        if not self._connected or (self.requires_calibration and not self._is_calibrated):
            return False
        if not await self._act("start"):
            return False
        self._start_producer()
        self._is_reading = True
        return True

    async def stop_data_reading(self) -> bool:
        self._stop_producer()
        self._is_reading = False
        return await self._act("stop")

    async def disconnect(self) -> bool:
        self._stop_producer()
        self._is_reading = False
        self._connected = False
        return await self._act("disconnect")

    async def restore_connection(self) -> bool:
        if not await self._act("restore"):
            return False
        if not self.restore_fixes_stall:
            return True  # claims success, but nothing changes
        self.stall_after = None  # the "connection" is back: produce again
        if self._connected and not self._running:
            # Same rules as a normal start: an
            # uncalibrated device refuses.
            return await self.start_data_reading()
        return True

    def test_connection(self) -> bool:
        return self._connected

    def get_device_info(self) -> dict:
        return {**super().get_device_info(), "serial_number": f"FAKE-{self.device_name}"}

    # ------------------------------------------------------------------
    #  Sample producer
    # ------------------------------------------------------------------

    def _start_producer(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(
            target=self._produce, daemon=True, name=f"Fake-{self.device_name}"
        )
        self._thread.start()

    def _stop_producer(self) -> None:
        self._running = False
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2.0)
        self._thread = None

    def _produce(self) -> None:
        per_tick = self.block_size or 1
        period = per_tick / self.rate_hz
        next_time = time.perf_counter()
        next_marker = next_time + (self.marker_period_s or 0.0)
        while self._running:
            if self.crash_after is not None and self._produced >= self.crash_after:
                marker = Path(self.crash_marker) if self.crash_marker else None
                if marker is None or not marker.exists():
                    if marker is not None:
                        marker.touch()
                    os._exit(3)
            if (self.stall_marker and not self._stall_checked
                    and self.stall_after is not None and self._produced >= self.stall_after):
                self._stall_checked = True
                marker = Path(self.stall_marker)
                if marker.exists():
                    self.stall_after = None  # an earlier worker already stalled
                else:
                    marker.touch()
            if self.stall_after is None or self._produced < self.stall_after:
                self._emit(per_tick)
            if self.marker_period_s and time.perf_counter() >= next_marker:
                self._markers_sent += 1
                markers = self.streams["MARKERS"]
                markers.data_queue.put({"timestamp": pylsl.local_clock(), "data": [float(self._markers_sent)]})
                markers.increment_sample_count()
                next_marker += self.marker_period_s
            next_time += period
            time.sleep(max(0.0, next_time - time.perf_counter()))

    def _emit(self, count: int) -> None:
        first = self._produced
        now = pylsl.local_clock()
        for stream in self.streams.values():
            if stream.is_marker_stream:
                continue
            channels = len(stream.channel_names)
            if self.block_size:
                stamps = now - (count - 1 - np.arange(count)) / self.rate_hz
                values = np.arange(first, first + count, dtype=float)[:, None] + np.arange(channels)
                stream.put_samples(stamps, values)
            else:
                stream.data_queue.put({
                    "timestamp": now,
                    "data": [float(first + i) for i in range(channels)],
                })
                stream.increment_sample_count()
        self._produced += count
