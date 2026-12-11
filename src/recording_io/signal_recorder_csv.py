"""Sessions the recorder saves today: CSV files plus a session manifest (format version 1).

A session is every file named ``recording_<YYYYMMDD>_<HHMMSS>_…`` in one folder
(``src/backend/recording_controller.py``):

- ``…_<device>_<stream>.csv`` per signal stream: ``timestamp, <channel>, …``
- ``…_markers.csv``: ``timestamp, type, number, name`` (markers, notes, events;
  pause/resume, stalled/recovered and rate_low/rate_ok become spans)
- ``…_session.json`` (``src/backend/session_manifest.py``, ``signal_recorder.session``
  version 1): devices, streams, channels with details, rates, the clock pair
- other files of the session (e.g. a device's ``…_calib.txt``) are listed only

Without a manifest (a recording that did not start cleanly, or a copy of only
the CSVs) the streams come from the CSV file names and headers: the device is
the name up to the last ``_`` (a stream name has none).

Samples are read whole on first use (pandas, in chunks for progress) and kept:
timestamps as float64, values as float32.
"""
from __future__ import annotations

import csv
import json
from dataclasses import replace
from datetime import datetime
import logging
import threading
from pathlib import Path

import numpy as np
import pandas as pd

from src.recording_io.base import Progress, RecordingError
from src.recording_io.model import Channel, Device, Event, Session, Stream, StreamData
from src.recording_io.signal_recorder import (  # noqa: F401 (describe, session_prefix: used from here too)
    MANIFEST_VERSIONS, SignalRecorderReader, describe, earliest, make_event, manifest_version, read_manifest,
    session_prefix, spans_of,
)

logger = logging.getLogger(__name__)

MANIFEST_SUFFIX = "_session.json"
MARKERS_SUFFIX = "_markers.csv"
# Values per chunk while reading a CSV (progress is reported after each): fewer rows for wide files.
CHUNK_VALUES = 2_000_000


def _manifest_version(path: Path) -> int | None:
    """The manifest's format version, or None if it isn't a readable recorder manifest."""
    return manifest_version(read_manifest(path))


def _csv_header(path: Path) -> list[str]:
    with open(path, newline="", encoding="utf-8") as handle:
        return next(csv.reader(handle), [])


def _first_and_last_time(path: Path) -> tuple[float | None, float | None]:
    """The first and last row's timestamp of a CSV, from its head and tail only."""
    def stamp(line: bytes) -> float | None:
        try:
            return float(line.split(b",", 1)[0])
        except ValueError:
            return None

    with open(path, "rb") as handle:
        head = handle.read(64 * 1024).splitlines()
        first = next((t for t in map(stamp, head[1:]) if t is not None), None)
        size = handle.seek(0, 2)
        handle.seek(max(0, size - 64 * 1024))
        tail = handle.read().splitlines()
        # Skip the tail's first line (the header, or cut in two by the seek); the last line may be
        # cut short too (a recording that did not stop cleanly): the newest whole one counts.
        last = next((t for t in map(stamp, reversed(tail[1:])) if t is not None), None)
    return first, last


class SignalRecorderCsvReader(SignalRecorderReader):
    FORMAT = "Signal Recorder CSV"

    @classmethod
    def probe(cls, path: Path) -> bool:
        path = Path(path)
        prefix = session_prefix(path)
        if prefix is None:
            return False
        try:
            manifest = path.parent / f"{prefix}{MANIFEST_SUFFIX}"
            if manifest.is_file():
                version = _manifest_version(manifest)
                if version is not None:
                    return version in MANIFEST_VERSIONS  # another version: another reader's
            return any(p.name != f"{prefix}{MARKERS_SUFFIX}" for p in path.parent.glob(f"{prefix}_*.csv"))
        except OSError:
            return False

    def __init__(self, path: Path):
        super().__init__(path)
        prefix = session_prefix(self.path)
        if prefix is None:
            raise RecordingError(f"{self.path.name} is not a file of a recording session.")
        self._prefix = prefix
        self._folder = self.path.parent
        self._files: dict[str, Path] = {}  # signal stream id -> its CSV
        self._data: dict[str, StreamData] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._session = self._open()

    @property
    def session(self) -> Session:
        return self._session

    # ── opening ───────────────────────────────────────────────────────────

    def _open(self) -> Session:
        manifest_path = self._folder / f"{self._prefix}{MANIFEST_SUFFIX}"
        manifest = None
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                self._problems.append(f"The session file {manifest_path.name} can't be read ({error}); "
                                      "the streams were found from the CSV files.")
        else:
            self._problems.append(f"There is no session file ({manifest_path.name}): the streams were found from "
                                  "the CSV files, so sampling rates, units and the time of day are not known.")
        if isinstance(manifest, dict) and manifest.get("devices") is not None:
            fields = self._from_manifest(manifest)
        else:
            fields = self._from_files()
        markers_name = (manifest or {}).get("markers_file") if isinstance(manifest, dict) else None
        events = self._read_events(self._folder / (markers_name or f"{self._prefix}{MARKERS_SUFFIX}"))
        files = tuple(sorted(self._folder.glob(f"{self._prefix}_*")))
        session = Session(id=self._prefix, folder=self._folder, files=files, events=events,
                          problems=tuple(self._problems), **fields)
        spans = spans_of(events, session.end_time if session.end_time is not None else session.time_range()[1])
        return replace(session, spans=spans)

    @staticmethod
    def _spans(events: tuple[Event, ...], end: float):
        return spans_of(events, end)

    def _signal_channels(self, device: str, name: str, entry: dict, channels: list[Channel]) -> list[Channel] | None:
        path = self._folder / str(entry.get("file", ""))
        if not entry.get("file") or not path.is_file():
            self._problems.append(f"{device} › {name}: its file {entry.get('file') or '(none)'} is missing.")
            return None
        self._files[f"{device}:{name}"] = path
        return self._match_header(device, name, path, channels)

    def _match_header(self, device: str, stream: str, path: Path, channels: list[Channel]) -> list[Channel]:
        """The CSV's own columns are what can be read: keep the manifest's details for those it names."""
        try:
            header = _csv_header(path)[1:]
        except (OSError, UnicodeDecodeError) as error:
            self._problems.append(f"{device} › {stream}: {path.name} can't be read ({error}).")
            return channels
        if [c.name for c in channels] == header:
            return channels
        self._problems.append(f"{device} › {stream}: the columns of {path.name} differ from the session file; "
                              "the file's columns are shown.")
        known = {c.name: c for c in channels}
        return [known.get(name, Channel(name)) for name in header]

    def _from_files(self) -> dict:
        by_device: dict[str, list[Stream]] = {}
        for path in sorted(self._folder.glob(f"{self._prefix}_*.csv")):
            if path.name == f"{self._prefix}{MARKERS_SUFFIX}":
                continue
            rest = path.stem[len(self._prefix) + 1:]
            device, _, stream = rest.rpartition("_")
            if not device:
                device, stream = rest, "DATA"
            try:
                header = _csv_header(path)
                first, last = _first_and_last_time(path)
            except (OSError, UnicodeDecodeError) as error:
                self._problems.append(f"{path.name} can't be read ({error}).")
                continue
            if len(header) < 2:
                continue
            self._files[f"{device}:{stream}"] = path
            by_device.setdefault(device, []).append(Stream(
                device=device, name=stream, channels=tuple(Channel(name) for name in header[1:]),
                first_time=first, last_time=last))
        devices = tuple(Device(name=name, streams=tuple(streams)) for name, streams in by_device.items())
        try:
            started_at = datetime.strptime(self._prefix[len("recording_"):], "%Y%m%d_%H%M%S").astimezone()
        except ValueError:
            started_at = None
        return dict(format=f"{self.FORMAT} (no session file)", devices=devices,
                    start_time=earliest(devices), started_at=started_at)

    def _read_events(self, path: Path) -> tuple[Event, ...]:
        if not path.is_file():
            return ()
        events, skipped = [], 0
        try:
            with open(path, newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    try:
                        time = float(row["timestamp"])
                    except (KeyError, TypeError, ValueError):
                        skipped += 1
                        continue
                    events.append(make_event(time, row.get("type"), row.get("number"), row.get("name")))
        except (OSError, UnicodeDecodeError, csv.Error) as error:
            self._problems.append(f"The markers file {path.name} can't be read ({error}).")
        if skipped:
            self._problems.append(f"{skipped} row(s) of {path.name} could not be read and are left out.")
        return tuple(sorted(events, key=lambda event: event.time))

    # ── samples ───────────────────────────────────────────────────────────

    def read(self, stream_id: str, start: float | None = None, end: float | None = None,
             progress: Progress | None = None) -> StreamData:
        path = self._files.get(stream_id)
        if path is None:
            raise RecordingError(f"{stream_id} is not a signal stream of this recording.")
        with self._locks.setdefault(stream_id, threading.Lock()):
            data = self._data.get(stream_id)
            if data is None:
                data = self._data[stream_id] = self._load(path, progress)
            elif progress is not None:
                progress(1.0)
        return data.between(start, end)

    def _load(self, path: Path, progress: Progress | None) -> StreamData:
        try:
            columns = len(_csv_header(path))
            if columns < 2:
                raise RecordingError(f"{path.name} has no channel columns.")
            dtype = {0: np.float64, **{i: np.float32 for i in range(1, columns)}}
            size = max(1, path.stat().st_size)
            time_parts, value_parts = [], []
            with open(path, "rb") as handle:
                chunks = pd.read_csv(handle, header=None, skiprows=1, names=range(columns), dtype=dtype,
                                     chunksize=max(1000, CHUNK_VALUES // columns), on_bad_lines="skip", engine="c")
                for chunk in chunks:
                    time_parts.append(chunk[0].to_numpy(np.float64))
                    value_parts.append(chunk.iloc[:, 1:].to_numpy(np.float32))
                    if progress is not None:
                        progress(min(0.99, handle.tell() / size))
        except (OSError, ValueError, pd.errors.ParserError) as error:
            raise RecordingError(f"{path.name} can't be read: {error}") from error
        if time_parts:
            times, values = np.concatenate(time_parts), np.concatenate(value_parts)
        else:
            times, values = np.empty(0), np.empty((0, columns - 1), dtype=np.float32)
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
