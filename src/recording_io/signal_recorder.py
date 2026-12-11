"""What every Signal Recorder session means, whatever its files: the session manifest
(``src/backend/session_manifest.py``, ``signal_recorder.session``), the markers' types and the
spans they make. ``SignalRecorderReader`` turns a manifest and the markers into a ``Session``;
the CSV and XDF readers add where the samples and the markers are.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

from src.recording_io.base import SessionReader
from src.recording_io.model import (
    MARKER, MARKERS, NOTE, PAUSE, SIGNALS, SLOW, STALL, SYSTEM, Channel, Device, Event, Span, Stream,
)

SESSION_NAME = re.compile(r"^(recording_(\d{8}_\d{6}))(?:_(.+)|\.xdf)$")
MANIFEST_FORMAT = "signal_recorder.session"
MANIFEST_VERSIONS = (1,)
# Events by their type in the markers (any other type is the recorder's own: SYSTEM).
MARKER_TYPES = {"marker", "device_marker"}
NOTE_TYPES = {"note"}
# Types that start a span: their end's type and the span's kind.
SPAN_TYPES = {"pause": ("resume", PAUSE), "stalled": ("recovered", STALL), "rate_low": ("rate_ok", SLOW)}
SPAN_ENDS = {end for end, _ in SPAN_TYPES.values()}


def _stream_name(text: str) -> tuple[str, str]:
    """``device/stream`` (the markers' name of a stream) as ``device:stream`` and ``device › stream``."""
    device, _, stream = text.rpartition("/")
    return (f"{device}:{stream}", f"{device} › {stream}") if device else ("", text)


def describe(kind: str, number: float | None, name: str) -> tuple[str, str, str]:
    """An event's line label (empty: no line of its own), its description and the stream it is about."""
    count = int(number) if number is not None and float(number).is_integer() else number
    shown = "" if count is None else str(count)
    if kind in MARKER_TYPES:
        label = f"{shown} {name}" if name and name != shown and shown else (name or shown)
        return label, ("Device marker " if kind == "device_marker" else "Marker ") + label, ""
    if kind in NOTE_TYPES:
        return "N", f"Note: {name}", ""
    if kind == "experiment_started":
        return "Experiment", f"Experiment started: {name}" if name else "Experiment started", ""
    if kind in ("pause", "resume"):
        return "", "Paused" if kind == "pause" else "Resumed", ""
    source, stream = _stream_name(name)
    if kind == "stalled":
        return "", f"{stream} stopped sending", source
    if kind == "recovered":
        return "", f"{stream} sends again", source
    if kind == "rate_low":
        return "", f"{stream} slow ({shown} % of its rate)", source
    if kind == "rate_ok":
        return "", f"{stream} back to its rate ({shown} %)", source
    if kind == "reconnect":
        return f"Reconnect {shown}", f"Reconnect attempt {shown}: {name}", ""
    if kind == "reconnect_gave_up":
        return "Gave up", f"Reconnecting gave up: {name}", ""
    return kind, f"{kind}: {name}" if name else kind, source


def make_event(time: float, kind: str, number_text, text: str) -> Event:
    """An event of the session's markers (a row: time, type, number, name)."""
    kind = (kind or "").strip()
    category = MARKER if kind in MARKER_TYPES else NOTE if kind in NOTE_TYPES else SYSTEM
    try:
        number = float(number_text) if number_text not in (None, "") else None
    except (TypeError, ValueError):
        number = None
    label, description, source = describe(kind, number, text or "")
    return Event(time=time, category=category, kind=kind, number=number, text=text or "",
                 source=source, label=label, description=description)


def session_prefix(path: Path) -> str | None:
    """``recording_<date>_<time>`` of a session file's name, or None."""
    match = SESSION_NAME.match(Path(path).name)
    return match.group(1) if match else None


def manifest_version(manifest) -> int | None:
    """The format version of a recorder manifest (a dict), or None if it isn't one."""
    if not isinstance(manifest, dict) or manifest.get("format") != MANIFEST_FORMAT:
        return None
    version = manifest.get("format_version")
    return version if isinstance(version, int) else None


def spans_of(events: tuple[Event, ...], end: float) -> tuple[Span, ...]:
    """Pause to resume, stalled to recovered, rate_low to rate_ok (per stream); open ones to ``end``."""
    spans, open_spans = [], {}
    ends = {end_type: start_type for start_type, (end_type, _) in SPAN_TYPES.items()}
    for event in events:
        if event.kind in SPAN_TYPES:
            open_spans.setdefault((event.kind, event.source), event)  # a repeated start: the first counts
        elif event.kind in ends:
            started = open_spans.pop((ends[event.kind], event.source), None)
            if started is not None:
                spans.append(Span(started.time, event.time, SPAN_TYPES[started.kind][1], started.source,
                                  started.describe()))
    for started in open_spans.values():
        spans.append(Span(started.time, max(end, started.time), SPAN_TYPES[started.kind][1], started.source,
                          started.describe()))
    return tuple(sorted(spans, key=lambda span: span.start))


def earliest(devices) -> float:
    firsts = [s.first_time for d in devices for s in d.streams if s.first_time is not None]
    return float(min(firsts)) if firsts else 0.0


def parse_time(text) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except (TypeError, ValueError):
        return None


def read_manifest(path: Path):
    """A manifest file's content, or None if it can't be read as JSON."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class SignalRecorderReader(SessionReader):
    """The manifest part of reading a Signal Recorder session (formats differ in where things are)."""

    FORMAT = "Signal Recorder"

    def __init__(self, path: Path):
        super().__init__(path)
        self._problems: list[str] = []

    def _signal_channels(self, device: str, stream: str, entry: dict,
                         channels: list[Channel]) -> list[Channel] | None:
        """A signal stream's channels as its samples can be read (None: it can't be read)."""
        raise NotImplementedError

    def _from_manifest(self, manifest: dict) -> dict:
        """Session fields (devices, start and end, clock, title…) from a manifest."""
        version = manifest.get("format_version")
        devices = []
        for entry in manifest.get("devices") or []:
            name = str(entry.get("name", ""))
            streams = [stream for stream in (self._manifest_stream(name, s) for s in entry.get("streams") or [])
                       if stream is not None]
            plugin = entry.get("plugin") or {}
            devices.append(Device(name=name, streams=tuple(streams), plugin=str(plugin.get("class", "")),
                                  info=dict(entry.get("info") or {}), settings=dict(entry.get("settings") or {})))
        clock = manifest.get("clock") or {}
        at_start, at_stop = clock.get("at_start") or {}, clock.get("at_stop") or {}
        start = at_start.get("shared")
        if start is None:
            start = earliest(devices)
        unix_offset = None
        if at_start.get("unix") is not None and at_start.get("shared") is not None:
            unix_offset = float(at_start["unix"]) - float(at_start["shared"])
        if manifest.get("stopped_at") is None:
            self._problems.append("The recording was not stopped cleanly: its end and row counts are not known, "
                                  "and the last moments may be missing.")
        extra = {key: manifest.get(key) for key in ("app", "session", "duration_s", "paused_s") if key in manifest}
        return dict(
            format=f"{self.FORMAT} (session v{version})",
            devices=tuple(devices),
            start_time=float(start),
            end_time=float(at_stop["shared"]) if at_stop.get("shared") is not None else None,
            unix_offset=unix_offset,
            started_at=parse_time(manifest.get("started_at")),
            title=str((manifest.get("session") or {}).get("preset") or ""),
            extra=extra,
        )

    def _manifest_stream(self, device: str, entry: dict) -> Stream | None:
        name = str(entry.get("name", ""))
        kind = MARKERS if entry.get("kind") == MARKERS else SIGNALS
        channels = [Channel(str(c.get("name", "")), str((c.get("details") or {}).get("unit") or ""),
                            dict(c.get("details") or {})) for c in entry.get("channels") or []]
        if kind == SIGNALS:
            channels = self._signal_channels(device, name, entry, channels)
            if channels is None:
                return None
        rate = entry.get("sampling_rate_hz")
        return Stream(device=device, name=name, channels=tuple(channels), kind=kind,
                      sampling_rate_hz=float(rate) if rate else None,
                      first_time=entry.get("first_timestamp"), last_time=entry.get("last_timestamp"),
                      sample_count=entry.get("rows_written"))
