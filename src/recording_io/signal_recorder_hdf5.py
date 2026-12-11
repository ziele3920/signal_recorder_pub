"""The recorder's HDF5 files (``recording_<date>_<time>.h5``, layout in ``hdf5.py``).

The session comes from the file's manifest (like the CSV and XDF sessions: ``SignalRecorderReader``),
events from ``/events``. ``read`` reads a stream's time stamps and only the values of the window
asked for, in slices (progress after each).
"""
from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path

import h5py
import numpy as np

from src.recording_io import hdf5
from src.recording_io.base import Progress, RecordingError
from src.recording_io.model import Channel, Event, Session, StreamData
from src.recording_io.signal_recorder import (
    MANIFEST_VERSIONS, SignalRecorderReader, make_event, manifest_version, spans_of,
)

# Values read at once (progress is reported after each slice).
SLICE_VALUES = 4_000_000


def session_manifest(path: Path, preset: str | None = None) -> dict | None:
    """The manifest of a recorder HDF5 file (None if it isn't one, or is another configuration's)."""
    try:
        if not h5py.is_hdf5(str(path)):
            return None
        with h5py.File(path, "r") as h5:
            if h5.attrs.get("format") != hdf5.FORMAT:
                return None
            manifest = json.loads(h5.attrs["manifest"])
    except (OSError, KeyError, ValueError):
        return None
    if not isinstance(manifest, dict):
        return None
    if preset is not None and (manifest.get("session") or {}).get("preset") != preset:
        return None
    return manifest


class SignalRecorderHdf5Reader(SignalRecorderReader):
    FORMAT = "Signal Recorder HDF5"

    @classmethod
    def probe(cls, path: Path) -> bool:
        path = Path(path)
        # .snirf: a file with a SNIRF group, renamed or copied for SNIRF tools
        return path.suffix.lower() in (".h5", ".hdf5", ".snirf") and hdf5.is_recorder_hdf5(path)

    def __init__(self, path: Path):
        super().__init__(path)
        try:
            self._h5 = h5py.File(self.path, "r")
            manifest = json.loads(self._h5.attrs["manifest"])
        except (OSError, KeyError, ValueError) as error:
            raise RecordingError(f"{self.path.name} can't be read: {error}") from error
        version = self._h5.attrs.get("format_version")
        if manifest_version(manifest) not in MANIFEST_VERSIONS:
            raise RecordingError(f"{self.path.name} was written by a newer recorder.")
        self._lock = threading.Lock()  # h5py handles: one reader at a time
        self._groups: dict[str, h5py.Group] = {}
        fields = self._from_manifest(manifest)
        fields["format"] = f"{self.FORMAT} (v{version})"
        events = self._events()
        session = Session(id=self.path.stem, folder=self.path.parent, files=(self.path,), events=events,
                          problems=tuple(self._problems), **fields)
        end = session.end_time if session.end_time is not None else session.time_range()[1]
        self._session = replace(session, spans=spans_of(events, end))

    @property
    def session(self) -> Session:
        return self._session

    def _signal_channels(self, device: str, name: str, entry: dict, channels: list[Channel]) -> list[Channel] | None:
        group = self._h5.get(f"streams/{device}/{name}")
        if not isinstance(group, h5py.Group) or "time" not in group or "values" not in group:
            self._problems.append(f"{device} › {name}: its data is missing from {self.path.name}.")
            return None
        self._groups[f"{device}:{name}"] = group
        names = [str(n) for n in group.attrs.get("channel_names", [])]
        if len(names) != group["values"].shape[1]:
            names = [f"ch{i + 1}" for i in range(group["values"].shape[1])]
        if [c.name for c in channels] == names:
            return channels
        known = {c.name: c for c in channels}
        return [known.get(label, Channel(label)) for label in names]

    def _events(self) -> tuple[Event, ...]:
        group = self._h5.get("events")
        if not isinstance(group, h5py.Group):
            return ()
        times = group["time"][:]
        kinds = group["type"].asstr()[:]
        numbers = group["number"][:]
        names = group["name"].asstr()[:]
        events = [make_event(float(t), str(k), None if np.isnan(n) else float(n), str(name))
                  for t, k, n, name in zip(times, kinds, numbers, names)]
        return tuple(sorted(events, key=lambda event: event.time))

    def files(self) -> dict[str, bytes]:
        """The calibration files kept in the file (name -> bytes)."""
        with self._lock:
            group = self._h5.get("files")
            return {name: bytes(group[name][:]) for name in group} if isinstance(group, h5py.Group) else {}

    def read(self, stream_id: str, start: float | None = None, end: float | None = None,
             progress: Progress | None = None) -> StreamData:
        group = self._groups.get(stream_id)
        if group is None:
            raise RecordingError(f"{stream_id} is not a signal stream of this recording.")
        try:
            with self._lock:
                times = group["time"][:]
                first = 0 if start is None else int(np.searchsorted(times, start, side="left"))
                last = len(times) if end is None else int(np.searchsorted(times, end, side="right"))
                values_set = group["values"]
                rows = max(1, SLICE_VALUES // max(1, values_set.shape[1]))
                parts = []
                for offset in range(first, last, rows):
                    parts.append(values_set[offset:min(last, offset + rows)])
                    if progress is not None:
                        progress(min(0.99, (offset + rows - first) / max(1, last - first)))
        except (OSError, KeyError, ValueError) as error:
            raise RecordingError(f"{stream_id} in {self.path.name} can't be read: {error}") from error
        values = (np.concatenate(parts) if parts else np.empty((0, values_set.shape[1]))).astype(np.float32, copy=False)
        if progress is not None:
            progress(1.0)
        return StreamData(times[first:last], values)

    def close(self) -> None:
        with self._lock:
            self._h5.close()
