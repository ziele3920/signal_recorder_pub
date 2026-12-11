"""XDF files: the recorder's (``recording_<date>_<time>.xdf``) and other XDF files (LabRecorder…).

The recorder's file (``src/backend/session_writers.py``) holds a stream per signal stream
(named ``device:stream``), ``Events`` (type, number, name: the markers CSV's rows), ``Session``
(the manifest as JSON: at start, and completed at stop) and ``Files``. Its session is read like
the CSV session's (``SignalRecorderReader``): devices, streams and the clock from the newest
``Session`` sample, events and spans from ``Events``.

Any other XDF file (no ``Session`` stream) is read from its stream headers: a device per numeric
stream (named by the stream), each string stream of type ``Markers`` gives markers (their first
channel's text).

Opening scans the chunks (``xdf.scan``) without decoding samples; a stream's samples are read
whole on first use and kept (time stamps float64, values float32).
"""
from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import replace
from pathlib import Path

import numpy as np

from src.recording_io import xdf
from src.recording_io.base import Progress, RecordingError
from src.recording_io.model import MARKER, SIGNALS, Channel, Device, Event, Session, Stream, StreamData
from src.recording_io.signal_recorder import (
    MANIFEST_VERSIONS, SignalRecorderReader, earliest, make_event, manifest_version, spans_of,
)

logger = logging.getLogger(__name__)

EVENTS_STREAM, SESSION_STREAM, FILES_STREAM = "Events", "Session", "Files"
# Characters a device or stream name of another XDF file must not have here (``device:stream`` keys).
_ODD = re.compile(r"[:<>\"/\\|?*\x00-\x1f]")


def session_manifest(path: Path, preset: str | None = None) -> dict | None:
    """The newest session manifest in a recorder XDF file (None if it has none). With ``preset``,
    None also when the session's configuration is another (decided from the start's manifest,
    so other configurations' files are not scanned to the end)."""
    try:
        with open(path, "rb") as handle:
            if handle.read(4) != xdf.MAGIC:
                return None
        scanned = xdf.scan(path)
    except (OSError, ValueError):
        return None
    stream = next((s for s in scanned.streams.values() if s.name == SESSION_STREAM), None)
    if stream is None:
        return None
    _, rows = xdf.read_strings(path, stream)
    manifests = [m for m in (_json(row[0]) for row in rows if row) if isinstance(m, dict)]
    if not manifests:
        return None
    if preset is not None and (manifests[0].get("session") or {}).get("preset") != preset:
        return None
    return manifests[-1]


def _json(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return None


class SignalRecorderXdfReader(SignalRecorderReader):
    FORMAT = "XDF"

    @classmethod
    def probe(cls, path: Path) -> bool:
        path = Path(path)
        return path.suffix.lower() == ".xdf" and xdf.is_xdf(path)

    def __init__(self, path: Path):
        super().__init__(path)
        try:
            self._scanned = xdf.scan(self.path)
        except (OSError, ValueError) as error:
            raise RecordingError(f"{self.path.name} can't be read: {error}") from error
        self._problems += self._scanned.problems
        self._by_id: dict[str, xdf.ScannedStream] = {}  # signal stream id -> its XDF stream
        self._data: dict[str, StreamData] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._session = self._open()

    @property
    def session(self) -> Session:
        return self._session

    def _named(self, name: str) -> xdf.ScannedStream | None:
        return next((s for s in self._scanned.streams.values() if s.name == name), None)

    # ── opening ───────────────────────────────────────────────────────────

    def _open(self) -> Session:
        manifest = None
        session_stream = self._named(SESSION_STREAM)
        if session_stream is not None and session_stream.type == "SessionInfo":
            _, rows = xdf.read_strings(self.path, session_stream)
            manifests = [m for m in (_json(row[0]) for row in rows if row) if isinstance(m, dict)]
            manifest = manifests[-1] if manifests else None
            if manifest is not None and manifest_version(manifest) not in MANIFEST_VERSIONS:
                self._problems.append("The session details are of a newer recorder; only the streams are shown.")
                manifest = None
        if manifest is not None:
            fields = self._from_manifest(manifest)
            fields["format"] = f"Signal Recorder XDF (session v{manifest.get('format_version')})"
            events = self._recorder_events()
        else:
            fields = self._from_headers()
            events = self._marker_events()
        session = Session(id=self.path.stem, folder=self.path.parent, files=(self.path,), events=events,
                          problems=tuple(self._problems), **fields)
        end = session.end_time if session.end_time is not None else session.time_range()[1]
        return replace(session, spans=spans_of(events, end))

    def _signal_channels(self, device: str, name: str, entry: dict, channels: list[Channel]) -> list[Channel] | None:
        stream = self._named(f"{device}:{name}")
        if stream is None or stream.channel_format not in xdf.NUMERIC_FORMATS:
            self._problems.append(f"{device} › {name}: its stream is missing from {self.path.name}.")
            return None
        self._by_id[f"{device}:{name}"] = stream
        labels = [c.get("label", "") for c in stream.channels()]
        if len(labels) != stream.channel_count:
            labels = [f"ch{i + 1}" for i in range(stream.channel_count)]
        if [c.name for c in channels] == labels:
            return channels
        self._problems.append(f"{device} › {name}: its channels in the file differ from the session details; "
                              "the file's channels are shown.")
        known = {c.name: c for c in channels}
        return [known.get(label, Channel(label)) for label in labels]

    def _recorder_events(self) -> tuple[Event, ...]:
        stream = self._named(EVENTS_STREAM)
        if stream is None:
            return ()
        times, rows = xdf.read_strings(self.path, stream)
        events = [make_event(time, *(list(row) + ["", "", ""])[:3]) for time, row in zip(times, rows)]
        return tuple(sorted(events, key=lambda event: event.time))

    def _from_headers(self) -> dict:
        """Devices from the stream headers of an XDF file without the recorder's session details."""
        devices, used = [], set()
        for stream in self._scanned.streams.values():
            if stream.channel_format not in xdf.NUMERIC_FORMATS:
                continue
            device = _ODD.sub("_", stream.name) or f"Stream {stream.stream_id}"
            while device.casefold() in used:
                device += "_"
            used.add(device.casefold())
            name = _ODD.sub("_", stream.type) or "DATA"
            labels = stream.channels()
            channels = [Channel(labels[i].get("label") or f"ch{i + 1}" if i < len(labels) else f"ch{i + 1}",
                                labels[i].get("unit", "") if i < len(labels) else "",
                                {k: v for k, v in labels[i].items() if k not in ("label", "unit")} if i < len(labels) else {})
                        for i in range(stream.channel_count)]
            first, last = (_number(stream.footer_field(f)) for f in ("first_timestamp", "last_timestamp"))
            count = _number(stream.footer_field("sample_count"))
            self._by_id[f"{device}:{name}"] = stream
            devices.append(Device(name=device, streams=(Stream(
                device=device, name=name, channels=tuple(channels), kind=SIGNALS,
                sampling_rate_hz=stream.nominal_srate or None, first_time=first, last_time=last,
                sample_count=int(count) if count is not None else None),)))
        return dict(format=self.FORMAT, devices=tuple(devices), start_time=earliest(devices))

    def _marker_events(self) -> tuple[Event, ...]:
        events = []
        for stream in self._scanned.streams.values():
            if stream.channel_format != xdf.STRING or stream.type.casefold() != "markers":
                continue
            times, rows = xdf.read_strings(self.path, stream)
            for time, row in zip(times, rows):
                text = row[0] if row else ""
                events.append(Event(time=time, category=MARKER, kind="marker", text=text, label=text,
                                    description=f"{stream.name}: {text}"))
        return tuple(sorted(events, key=lambda event: event.time))

    # ── samples ───────────────────────────────────────────────────────────

    def read(self, stream_id: str, start: float | None = None, end: float | None = None,
             progress: Progress | None = None) -> StreamData:
        stream = self._by_id.get(stream_id)
        if stream is None:
            raise RecordingError(f"{stream_id} is not a signal stream of this recording.")
        with self._locks.setdefault(stream_id, threading.Lock()):
            data = self._data.get(stream_id)
            if data is None:
                data = self._data[stream_id] = self._load(stream, progress)
            elif progress is not None:
                progress(1.0)
        return data.between(start, end)

    def _load(self, stream: xdf.ScannedStream, progress: Progress | None) -> StreamData:
        channels = stream.channel_count
        time_parts, value_parts, last = [], [], 0.0
        try:
            for content in xdf.read_chunks(self.path, stream, progress):
                times, values = xdf.decode_numeric(content, channels, stream.channel_format,
                                                   stream.nominal_srate, last)
                if len(times):
                    last = float(times[-1])
                    time_parts.append(times)
                    value_parts.append(values.astype(np.float32, copy=False))
        except (OSError, ValueError, KeyError, IndexError) as error:
            raise RecordingError(f"{stream.name} in {self.path.name} can't be read: {error}") from error
        if time_parts:
            times, values = np.concatenate(time_parts), np.concatenate(value_parts)
        else:
            times, values = np.empty(0), np.empty((0, channels), dtype=np.float32)
        keep = np.isfinite(times)
        if not keep.all():
            times, values = times[keep], values[keep]
        if len(times) > 1 and np.any(np.diff(times) < 0):
            order = np.argsort(times, kind="stable")
            times, values = times[order], values[order]
        if progress is not None:
            progress(1.0)
        return StreamData(times, values)

    def close(self) -> None:
        self._data.clear()


def _number(text):
    try:
        return float(text) if text not in (None, "") else None
    except ValueError:
        return None
