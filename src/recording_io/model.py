"""A recording session as the viewer sees it, whatever format it was saved in.

Readers (``base.SessionReader``) fill these in from their files; nothing here
knows a file format. Times are seconds on the session's own clock (for the
recorder: the shared clock, ``src/shared_clock.py``), the clock every stream
and event of the session was stamped with. ``Session.start_time`` is when the
recording started on that clock; ``Session.unix_offset`` turns a time into
unix time (wall clock) when the format knows it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

# What a stream carries: samples of its channels, or events (markers).
SIGNALS, MARKERS = "signals", "markers"

# What an event is, for showing and hiding them by group.
MARKER, NOTE, SYSTEM = "marker", "note", "system"

# What a span of time is (all noticed by the recorder: the SYSTEM group).
PAUSE, STALL, SLOW = "pause", "stall", "slow"


@dataclass(frozen=True)
class Channel:
    name: str
    unit: str = ""
    details: dict = field(default_factory=dict)  # whatever the format knows (wavelength, type, gain…)


@dataclass(frozen=True)
class Stream:
    """One stream of a device: channels sampled together on one clock."""

    device: str
    name: str
    channels: tuple[Channel, ...]
    kind: str = SIGNALS
    sampling_rate_hz: float | None = None  # nominal; None if unknown or irregular
    first_time: float | None = None  # when known without reading the data
    last_time: float | None = None
    sample_count: int | None = None

    @property
    def id(self) -> str:
        """``device:stream``."""
        return f"{self.device}:{self.name}"

    def signal_key(self, channel: Channel | str) -> str:
        """``device:stream:signal`` of one of its channels."""
        return f"{self.id}:{channel.name if isinstance(channel, Channel) else channel}"

    def signal_keys(self) -> list[str]:
        return [self.signal_key(channel) for channel in self.channels]


@dataclass(frozen=True)
class Device:
    name: str
    streams: tuple[Stream, ...]
    plugin: str = ""  # what recorded it (e.g. the recorder's plugin class)
    info: dict = field(default_factory=dict)  # the hardware: serial number, model…
    settings: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Event:
    """Something at a moment of the session: a marker, a note, or what the recorder noticed."""

    time: float
    category: str  # MARKER, NOTE or SYSTEM
    kind: str  # the format's own type, e.g. "device_marker", "pause", "stalled"
    number: float | None = None
    text: str = ""
    source: str = ""  # the stream it is about (``device:stream``), if any
    label: str = ""  # short, for a line on the plots ("" : not drawn as a line, e.g. the start of a span)
    description: str = ""  # for people, e.g. in a list of events

    def describe(self) -> str:
        return self.description or self.text or self.kind


@dataclass(frozen=True)
class Span:
    """A stretch of the session: a pause, a stalled or a slow stream (``source``: ``device:stream``;
    "" for the whole session)."""

    start: float
    end: float
    kind: str  # PAUSE, STALL or SLOW
    source: str = ""
    description: str = ""


@dataclass(frozen=True)
class Session:
    """What a reader knows about a session once opened (the samples are read on demand)."""

    id: str  # e.g. "recording_20261028_112724"
    folder: Path
    format: str  # e.g. "Signal Recorder CSV (session v1)"
    devices: tuple[Device, ...]
    events: tuple[Event, ...] = ()
    spans: tuple[Span, ...] = ()
    start_time: float = 0.0  # when the recording started, on the session's clock
    end_time: float | None = None  # when it stopped (None: unknown, e.g. not stopped cleanly)
    unix_offset: float | None = None  # unix time = time + unix_offset; None if unknown
    started_at: datetime | None = None  # wall clock of the start, for people
    title: str = ""  # e.g. the recorder's preset name
    files: tuple[Path, ...] = ()  # the session's files
    problems: tuple[str, ...] = ()  # what is missing or odd, in words for the user
    extra: dict = field(default_factory=dict)  # anything else the format keeps (shown as is)

    def streams(self, kind: str | None = SIGNALS) -> list[Stream]:
        """Every stream of every device (of ``kind``; None: all)."""
        return [stream for device in self.devices for stream in device.streams if kind is None or stream.kind == kind]

    def stream(self, stream_id: str) -> Stream:
        for stream in self.streams(kind=None):
            if stream.id == stream_id:
                return stream
        raise KeyError(stream_id)

    def signal_keys(self) -> list[str]:
        """``device:stream:signal`` of every channel of every signal stream, in order."""
        return [key for stream in self.streams() for key in stream.signal_keys()]

    def time_range(self) -> tuple[float, float]:
        """From the earliest to the latest moment known without reading samples (start and end, the
        streams' first and last samples, the events)."""
        times = [self.start_time] + [t for t in (self.end_time,) if t is not None]
        for stream in self.streams():
            times += [t for t in (stream.first_time, stream.last_time) if t is not None]
        times += [event.time for event in self.events]
        return min(times), max(times)


@dataclass(frozen=True)
class StreamData:
    """Samples of one stream: ``times`` (n,) float64, sorted; ``values`` (n, channels) float32,
    NaN where a sample had no value."""

    times: np.ndarray
    values: np.ndarray

    def __len__(self) -> int:
        return len(self.times)

    def between(self, start: float | None, end: float | None) -> "StreamData":
        """The samples from ``start`` to ``end`` (inclusive; None: no limit)."""
        first = 0 if start is None else int(np.searchsorted(self.times, start, side="left"))
        last = len(self.times) if end is None else int(np.searchsorted(self.times, end, side="right"))
        return StreamData(self.times[first:last], self.values[first:last])
