"""Time from the start of a session: labels like ``02:15``, ``1:02:15`` or ``02:15.5``, ticks at
steps people count in (1, 2, 5, 10, 15, 30 s, 1, 2, 5, 10, 15, 30 min, 1 h…).

Times are on the session's clock; ``start`` (``Session.start_time``) is zero.
Samples recorded before the start get negative times (``-00:05``).
"""
from __future__ import annotations

import math

from src.ui_common.plots import TimeAxisItem

# Tick steps (seconds), smallest first.
STEPS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200,
         10800, 21600, 43200, 86400)
# About this many labelled ticks across an axis, at most.
MAX_TICKS = 8
# A labelled tick needs about this much room (px).
TICK_PX = 70


def format_elapsed(seconds: float, step: float = 1.0) -> str:
    """``mm:ss`` (``h:mm:ss`` from an hour on), with tenths or hundredths when ``step`` is that small."""
    decimals = 0 if step >= 1 else 1 if step >= 0.1 else 2
    sign = "-" if seconds < 0 and round(abs(seconds), decimals) > 0 else ""
    seconds = round(abs(seconds), decimals)
    whole = int(math.floor(seconds))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    fraction = f"{seconds - whole:.{decimals}f}"[1:] if decimals else ""
    if hours:
        return f"{sign}{hours}:{minutes:02d}:{secs:02d}{fraction}"
    return f"{sign}{minutes:02d}:{secs:02d}{fraction}"


def tick_step(span: float, ticks: int = MAX_TICKS) -> float:
    """The smallest step in ``STEPS`` giving at most ``ticks`` ticks over ``span`` seconds."""
    for step in STEPS:
        if span / step <= ticks:
            return step
    return STEPS[-1] * math.ceil(span / (STEPS[-1] * ticks))


class ElapsedAxisItem(TimeAxisItem):
    """A time axis in time from ``start``, ticked at steps people count in."""

    def __init__(self, start: float = 0.0, **kwargs):
        self.start = float(start)
        self._step = 1.0
        super().__init__(formatter=lambda value: format_elapsed(value - self.start, self._step), **kwargs)

    def tickValues(self, minVal, maxVal, size):
        span = maxVal - minVal
        if not span > 0 or not math.isfinite(span):
            return []
        step = tick_step(span, max(2, min(MAX_TICKS, int(size / TICK_PX))))
        self._step = step
        first = math.ceil((minVal - self.start) / step) * step + self.start
        count = int((maxVal - first) / step) + 1
        return [(step, [first + i * step for i in range(max(0, count))])]
