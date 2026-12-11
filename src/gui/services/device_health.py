"""What a device's chip in the header says while recording.

Green while data flows, amber when a stream is slow (the health monitor's
rate warning, ``on_stream_rate``), red while it is being reconnected (after a
stall, with the attempt number from ``on_restore_attempt``). The tooltip gives
each stream's measured rate, computed here from the sample counts of
successive ``get_devices_status()`` calls.
"""
from __future__ import annotations

from dataclasses import dataclass, field

OK, SLOW, RECONNECTING = "ok", "slow", "reconnecting"


@dataclass(frozen=True)
class DeviceHealth:
    state: str  # OK, SLOW or RECONNECTING
    text: str = ""  # e.g. "slow 45 %", "reconnecting · attempt 2"
    rates: list[str] = field(default_factory=list)  # tooltip lines, one per stream


class RateMeter:
    """Measured sample rates from the streams' sample counters."""

    def __init__(self) -> None:
        self._last: dict[tuple[str, str], tuple[float, int]] = {}
        self.rates: dict[tuple[str, str], float] = {}

    def update(self, devices: list[dict], now: float) -> dict[tuple[str, str], float]:
        for device in devices:
            for stream in device.get("streams", []):
                key = (str(device.get("name", "")), str(stream.get("name", "")))
                count = int(stream.get("sample_count") or 0)
                previous = self._last.get(key)
                if previous is not None and now > previous[0] and count >= previous[1]:
                    self.rates[key] = (count - previous[1]) / (now - previous[0])
                self._last[key] = (now, count)
        return dict(self.rates)

    def reset(self) -> None:
        self._last.clear()
        self.rates.clear()


def _rate_line(stream: dict, measured: float | None) -> str:
    nominal = stream.get("sampling_rate") or 0
    if measured is None:
        return f"{stream['name']}: measuring…"
    if nominal:
        return f"{stream['name']}: {measured:.0f} Hz of {nominal:g} Hz"
    return f"{stream['name']}: {measured:.0f} Hz"


def device_health(device: dict, measured: dict[tuple[str, str], float],
                  slow: dict[tuple[str, str], int], reconnecting: dict[str, int | None]) -> DeviceHealth:
    """The chip of ``device`` (an entry of ``get_devices_status()["devices"]``).

    Args:
        measured: (device, stream) -> samples per second, from RateMeter.
        slow: (device, stream) -> percent of its rate, for the streams reported slow.
        reconnecting: device -> the current reconnect attempt (None before the first).
    """
    name = str(device.get("name", ""))
    streams = [s for s in device.get("streams", []) if s.get("kind") != "markers"]
    rates = [_rate_line(stream, measured.get((name, stream["name"]))) for stream in streams]
    if name in reconnecting:
        attempt = reconnecting[name]
        return DeviceHealth(RECONNECTING, "reconnecting" + (f" · attempt {attempt}" if attempt else ""), rates)
    slow_streams = [(s["name"], slow[(name, s["name"])]) for s in streams if (name, s["name"]) in slow]
    if slow_streams:
        stream, percent = min(slow_streams, key=lambda item: item[1])
        prefix = f"{stream} " if len(streams) > 1 else ""
        return DeviceHealth(SLOW, f"{prefix}slow {percent} %", rates)
    return DeviceHealth(OK, "", rates)
