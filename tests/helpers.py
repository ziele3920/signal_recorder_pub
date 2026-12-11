"""Helpers shared by the tests (importable, unlike conftest fixtures)."""

import asyncio
import csv
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

FAKE_MODULE = "tests.fakes.fake_device"


def wait_until(predicate, timeout: float = 10.0, interval: float = 0.02) -> bool:
    """Poll ``predicate`` until it is true or ``timeout`` passes; return its last value."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


async def async_wait_until(predicate, timeout: float = 10.0, interval: float = 0.05) -> bool:
    """``wait_until`` for coroutines: keeps the event loop running while polling."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval)
    return bool(predicate())


class LoopWatch:
    """Measures the longest the running event loop was blocked (``async with``).

    A GUI on the same loop (qasync) can't repaint or react for that long.
    """

    def __init__(self, tick: float = 0.02):
        self.tick = tick
        self.longest_block = 0.0
        self._running = False
        self._task = None

    async def __aenter__(self):
        self._running = True
        self._task = asyncio.create_task(self._watch())
        await asyncio.sleep(0)
        return self

    async def __aexit__(self, *exc):
        self._running = False
        await self._task

    async def _watch(self):
        last = time.perf_counter()
        while self._running:
            await asyncio.sleep(self.tick)
            now = time.perf_counter()
            self.longest_block = max(self.longest_block, now - last - self.tick)
            last = now


def read_csv(path) -> tuple[list[str], list[list[float]]]:
    """Return (header, rows as floats) of a recorded CSV."""
    with open(path, newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    return rows[0], [[float(value) for value in row] for row in rows[1:]]


def fake_spec(name: str, **kwargs):
    """DeviceSpec of the FakeDevice test double, for process-isolated tests."""
    from src.backend.device_ipc import DeviceSpec

    return DeviceSpec(FAKE_MODULE, "FakeDevice", name, dict(kwargs), ["DATA"])


def sim_spec(name: str, sampling_rate: float = 35.0):
    """DeviceSpec of the Spectrum C23 simulator."""
    from src.backend.device_ipc import DeviceSpec

    return DeviceSpec(
        "spectrum_c23", "SpectrumC23Sim", name,
        {"sampling_rate": sampling_rate, "read_raw_signals": True, "read_haemo_signals": True},
        ["DATA"],
    )


class Events:
    """Records every orchestrator callback (they may fire on backend threads)."""

    def __init__(self, orchestrator=None):
        self.states = []
        self.errors = []
        self.progress = []
        self.stalled = []
        self.recovered = []
        self.restore_failed = []
        self.restore_succeeded = []
        self.previews = []
        self.notices = []
        self.markers = []
        self.rates = []
        self.attempts = []
        if orchestrator is not None:
            self.attach(orchestrator)

    def attach(self, orchestrator) -> None:
        orchestrator.set_callbacks(
            on_state_change=lambda state: self.states.append(state.value),
            on_error=self.errors.append,
            on_progress=lambda message, details: self.progress.append(message),
            on_device_stalled=lambda device, stream: self.stalled.append((device, stream)),
            on_device_recovered=lambda device, stream: self.recovered.append((device, stream)),
            on_restore_failed=self.restore_failed.append,
            on_restore_succeeded=self.restore_succeeded.append,
            on_preview_samples=lambda device, stream, rows: self.previews.append((device, stream, len(rows))),
            on_device_notice=lambda device, message: self.notices.append((device, message)),
            on_device_marker=lambda device, stream, timestamp, number, name: self.markers.append(
                (device, stream, number, name)),
            on_stream_rate=lambda device, stream, percent, low: self.rates.append((device, stream, percent, low)),
            on_restore_attempt=lambda device, attempt, outcome: self.attempts.append((device, attempt, outcome)),
        )
