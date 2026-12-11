"""Times and lengths as people read them, the same in every app."""
from __future__ import annotations

from datetime import datetime


def format_length(seconds: float) -> str:
    """E.g. ``7 s``, ``12 min 40 s``, ``2 h 1 min``."""
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours} h {minutes} min"
    if minutes:
        return f"{minutes} min {secs} s"
    return f"{secs} s"


def format_when(moment: datetime) -> str:
    """E.g. ``28 Oct 2026, 12:27`` (in local time if ``moment`` knows its time zone)."""
    if moment.tzinfo is not None:
        moment = moment.astimezone()
    return f"{moment.day} {moment:%b %Y, %H:%M}"
