"""SNIRF files (``.snirf``, https://github.com/fNIRS/snirf): fNIRS recordings of any program
(CortiView, Homer3, MNE, NIRx…), read with h5py.

What becomes what:

- a device per ``/nirs`` group (``/nirs1``, ``/nirs2``…), named from its ``metaDataTags``
  (``Model`` and ``SerialNumber``, else ``NIRS``); the tags are its ``info``
- a stream per ``data`` block: ``Intensity`` when every channel is raw (``dataType`` 1), ``Hb``
  for HbO/HbR/HbT, else ``Processed``; channels named ``<source>-<detector> <wavelength>`` (raw)
  or ``<source>-<detector> <label>`` (processed) from the probe's labels, like the recorder's
  C23 channels; details: source, detector, wavelength, data type, unit
- the ``aux`` signals: one ``AUX`` stream for those sharing a time vector (CortiView's IMU),
  else a stream per aux signal
- each ``stim`` group's rows (onset, duration, amplitude) become markers named by the stim

Times are in seconds from the measurement's start (``MeasurementDate``/``MeasurementTime`` give
the wall clock when present). A time vector may also be ``[start, spacing]`` (regular sampling).
``read`` reads the stream's times and only the window's rows, in slices; nothing is kept.
"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import h5py
import numpy as np

from src.recording_io.base import Progress, RecordingError, SessionReader
from src.recording_io.model import MARKER, Channel, Device, Event, Session, Stream, StreamData

# Rows read at once (progress is reported after each slice).
SLICE_VALUES = 4_000_000
HB_LABELS = {"HbO", "HbR", "HbT"}
_NIRS = re.compile(r"^nirs\d*$")
_DATA = re.compile(r"^data\d+$")
_INDEXED = re.compile(r"^(\D+)(\d*)$")
_ODD = re.compile(r"[:<>\"/\\|?*\x00-\x1f]")


def _text(node) -> str:
    """A scalar string (or number) dataset as text."""
    value = node[()]
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    if isinstance(value, np.ndarray):
        value = value.ravel()[0] if value.size else ""
        return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)
    return str(value)


def _texts(node) -> list[str]:
    values = node[()]
    values = np.atleast_1d(values)
    return [v.decode("utf-8", "replace") if isinstance(v, bytes) else str(v) for v in values]


def _number(group, name: str, default=None):
    if name not in group:
        return default
    value = np.ravel(group[name][()])
    return value[0].item() if value.size else default


def _indexed(group, prefix: str) -> list[str]:
    """Members ``<prefix>``, ``<prefix>1``, ``<prefix>2``… in their number's order."""
    found = []
    for key in group:
        match = _INDEXED.match(key)
        if match and match[1] == prefix:
            found.append((int(match[2]) if match[2] else 0, key))
    return [key for _, key in sorted(found)]


def _times(node) -> np.ndarray:
    """A time vector, or ``[start, spacing]`` turned into one (needs the sample count)."""
    return np.asarray(node[()], dtype=np.float64).ravel()


@dataclass
class _Source:
    """Where a stream's samples are: one dataset (n, channels), or several aux datasets (n,)."""

    time_path: str
    value_paths: list[str]
    count: int
    regular: tuple[float, float] | None = None  # (start, spacing) when the time vector is that form
    times: np.ndarray | None = field(default=None, repr=False)


class SnirfReader(SessionReader):
    FORMAT = "SNIRF"

    @classmethod
    def probe(cls, path: Path) -> bool:
        path = Path(path)
        if path.suffix.lower() != ".snirf":
            return False
        try:
            if not h5py.is_hdf5(str(path)):
                return False
            with h5py.File(path, "r") as h5:
                return any(_NIRS.match(key) for key in h5)
        except OSError:
            return False

    def __init__(self, path: Path):
        super().__init__(path)
        try:
            self._h5 = h5py.File(self.path, "r")
        except OSError as error:
            raise RecordingError(f"{self.path.name} can't be read: {error}") from error
        self._lock = threading.Lock()
        self._sources: dict[str, _Source] = {}
        self._problems: list[str] = []
        try:
            self._session = self._open()
        except (KeyError, ValueError, TypeError, OSError) as error:
            self._h5.close()
            raise RecordingError(f"{self.path.name} is not a SNIRF file this app can read: {error}") from error

    @property
    def session(self) -> Session:
        return self._session

    # ── opening ───────────────────────────────────────────────────────────

    def _open(self) -> Session:
        version = _text(self._h5["formatVersion"]) if "formatVersion" in self._h5 else "?"
        devices, events, started_at, app, names = [], [], None, "", set()
        groups = sorted((k for k in self._h5 if _NIRS.match(k)), key=lambda k: int(k[4:] or 0))
        if not groups:
            raise ValueError("it has no /nirs group")
        for group_name in groups:
            nirs = self._h5[group_name]
            tags = self._tags(nirs)
            started_at = started_at or self._start(tags)
            app = app or " ".join(v for v in (tags.get("AppName"), tags.get("SoftwareVersion")) if v)
            device = _ODD.sub("_", " ".join(v for v in (tags.get("Model"), tags.get("SerialNumber")) if v)) or "NIRS"
            while device.casefold() in names:
                device += " 2" if not device[-1].isdigit() else "_"
            names.add(device.casefold())
            streams = self._data_streams(device, group_name, nirs) + self._aux_streams(device, group_name, nirs)
            devices.append(Device(name=device, streams=tuple(streams), plugin="SNIRF", info=tags))
            events += self._stims(nirs, device if len(groups) > 1 else "")
        events.sort(key=lambda event: event.time)
        firsts = [s.first_time for d in devices for s in d.streams if s.first_time is not None]
        lasts = [s.last_time for d in devices for s in d.streams if s.last_time is not None]
        subject = (devices[0].info.get("SubjectID") or "") if devices else ""
        return Session(
            id=self.path.stem, folder=self.path.parent, files=(self.path,),
            format=f"SNIRF {version}" + (f" ({app})" if app else ""),
            devices=tuple(devices), events=tuple(events),
            start_time=min(firsts + [0.0]) if firsts else 0.0, end_time=max(lasts) if lasts else None,
            unix_offset=started_at.timestamp() if started_at else None, started_at=started_at,
            title=subject if subject.casefold() not in ("", "default", "unknown", "anonymous") else "",
            problems=tuple(self._problems),
        )

    @staticmethod
    def _tags(nirs) -> dict:
        tags = {}
        group = nirs.get("metaDataTags")
        if isinstance(group, h5py.Group):
            for key, node in group.items():
                if isinstance(node, h5py.Dataset) and node.size == 1:  # scalars only (not CortiView's arrays)
                    tags[key] = _text(node)
        return tags

    @staticmethod
    def _start(tags: dict) -> datetime | None:
        """The measurement's start from ``MeasurementDate`` (YYYY-MM-DD) and ``MeasurementTime``
        (hh:mm:ss[.s][TZ]); local time when it has no time zone."""
        date, time = tags.get("MeasurementDate", ""), tags.get("MeasurementTime", "")
        if not date or date.casefold() == "unknown":
            return None
        text = f"{date}T{time}" if time and time.casefold() != "unknown" else date
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        return moment if moment.tzinfo else moment.astimezone()

    def _probe_labels(self, nirs, key: str, prefix: str, count: int) -> list[str]:
        probe = nirs.get("probe")
        if isinstance(probe, h5py.Group) and key in probe:
            labels = _texts(probe[key])
            if len(labels) >= count:
                return labels
        return [f"{prefix}{i + 1}" for i in range(count)]

    def _data_streams(self, device: str, group_name: str, nirs) -> list[Stream]:
        probe = nirs.get("probe")
        wavelengths = np.ravel(probe["wavelengths"][()]).tolist() if isinstance(probe, h5py.Group) \
            and "wavelengths" in probe else []
        streams, used = [], set()
        for data_name in [k for k in _indexed(nirs, "data") if _DATA.match(k)]:
            data = nirs[data_name]
            if "dataTimeSeries" not in data or "time" not in data:
                self._problems.append(f"{device}: {data_name} has no data or no time; it is left out.")
                continue
            lists = [data[k] for k in _indexed(data, "measurementList") if k != "measurementLists"]
            if "measurementLists" in data and not lists:
                lists = self._compact_lists(data["measurementLists"])
            series = data["dataTimeSeries"]
            columns = series.shape[1] if series.ndim == 2 else 1
            if len(lists) != columns:
                self._problems.append(f"{device}: {data_name} has {columns} columns but {len(lists)} "
                                      "measurement lists; its channels are numbered instead.")
                lists = [None] * columns
            sources = max([_number(m, "sourceIndex", 0) or 0 for m in lists if m is not None] + [0])
            detectors = max([_number(m, "detectorIndex", 0) or 0 for m in lists if m is not None] + [0])
            source_labels = self._probe_labels(nirs, "sourceLabels", "S", sources)
            detector_labels = self._probe_labels(nirs, "detectorLabels", "D", detectors)
            channels, types, seen = [], set(), set()
            for index, entry in enumerate(lists):
                channel = self._channel(index, entry, source_labels, detector_labels, wavelengths)
                name = channel.name
                while name in seen:
                    name += "'"
                seen.add(name)
                channels.append(Channel(name, channel.unit, channel.details))
                types.add(channel.details.get("data_type_label") or channel.details.get("data_type"))
            if types <= {1}:
                name = "Intensity"
            elif types <= HB_LABELS:
                name = "Hb"
            else:
                name = "Processed"
            base = name
            for number in range(2, 100):
                if name.casefold() not in used:
                    break
                name = f"{base} {number}"
            used.add(name.casefold())
            stream = self._stream(device, name, channels, f"{group_name}/{data_name}/time",
                                  [f"{group_name}/{data_name}/dataTimeSeries"], series.shape[0])
            if stream is not None:
                streams.append(stream)
        return streams

    @staticmethod
    def _compact_lists(group) -> list:
        """SNIRF 1.1's ``measurementLists`` (arrays per field) as one dict per channel."""
        fields = {key: np.ravel(node[()]) for key, node in group.items() if isinstance(node, h5py.Dataset)}
        count = max((len(v) for v in fields.values()), default=0)
        return [{key: np.asarray([values[i]]) for key, values in fields.items() if i < len(values)}
                for i in range(count)]

    @staticmethod
    def _channel(index: int, entry, source_labels, detector_labels, wavelengths) -> Channel:
        if entry is None:
            return Channel(f"ch{index + 1}")

        def number(name):
            value = entry.get(name)
            if value is None:
                return None
            value = np.ravel(value[()] if hasattr(value, "shape") and not isinstance(value, np.ndarray) else value)
            return value[0].item() if value.size else None

        def text(name):
            value = entry.get(name)
            if value is None:
                return ""
            raw = value[()] if not isinstance(value, np.ndarray) else value.ravel()[0]
            if isinstance(raw, np.ndarray):
                raw = raw.ravel()[0] if raw.size else ""
            return raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)

        source, detector = number("sourceIndex"), number("detectorIndex")
        wavelength_index, data_type = number("wavelengthIndex"), number("dataType")
        label = text("dataTypeLabel")
        pair = (f"{source_labels[source - 1] if source and source <= len(source_labels) else f'S{source}'}-"
                f"{detector_labels[detector - 1] if detector and detector <= len(detector_labels) else f'D{detector}'}")
        wavelength = (wavelengths[wavelength_index - 1]
                      if wavelength_index and 0 < wavelength_index <= len(wavelengths) else None)
        if data_type == 1 or not label:
            suffix = f"{wavelength:g}" if wavelength is not None else f"w{wavelength_index}"
        else:
            suffix = label
        details = {"source": source, "detector": detector, "data_type": data_type}
        if wavelength is not None:
            details["wavelength"] = wavelength
        if label:
            details["data_type_label"] = label
        unit = text("dataUnit")
        if unit:
            details["unit"] = unit
        return Channel(_ODD.sub("_", f"{pair} {suffix}"), unit, details)

    def _aux_streams(self, device: str, group_name: str, nirs) -> list[Stream]:
        """``aux`` signals sharing a time vector as one ``AUX`` stream, others one stream each."""
        by_time: dict[tuple, list[str]] = {}
        times_of: dict[str, np.ndarray] = {}
        for key in _indexed(nirs, "aux"):
            aux = nirs[key]
            if "dataTimeSeries" not in aux or "time" not in aux:
                continue
            times = _times(aux["time"])
            times_of[key] = times
            match = next((k for k, members in by_time.items()
                          if np.array_equal(times_of[members[0]], times)), None)
            by_time.setdefault(match if match is not None else (key,), []).append(key)
        streams, single = [], len(by_time) == 1
        for members in by_time.values():
            names = []
            for key in members:
                aux = nirs[key]
                name = _ODD.sub("_", _text(aux["name"])) if "name" in aux else key
                names.append(name)
            channels = [Channel(name, _text(nirs[key]["dataUnit"]) if "dataUnit" in nirs[key] else "")
                        for name, key in zip(names, members)]
            stream_name = "AUX" if single else (names[0] if len(members) == 1 else f"AUX {members[0]}")
            count = nirs[members[0]]["dataTimeSeries"].shape[0]
            stream = self._stream(device, _ODD.sub("_", stream_name), channels, f"{group_name}/{members[0]}/time",
                                  [f"{group_name}/{key}/dataTimeSeries" for key in members], count)
            if stream is not None:
                streams.append(stream)
        return streams

    def _stream(self, device: str, name: str, channels, time_path: str, value_paths, count: int) -> Stream | None:
        times = _times(self._h5[time_path])
        regular = None
        if len(times) == 2 and count != 2:  # [start, spacing]
            regular = (float(times[0]), float(times[1]))
            first, last = regular[0], regular[0] + regular[1] * max(0, count - 1)
            rate = 1.0 / regular[1] if regular[1] > 0 else None
        elif len(times) != count:
            self._problems.append(f"{device} › {name}: its time vector ({len(times)}) and data ({count}) "
                                  "differ in length; it is left out.")
            return None
        else:
            first, last = (float(times[0]), float(times[-1])) if count else (None, None)
            spacing = float(np.median(np.diff(times))) if count > 1 else 0.0
            rate = 1.0 / spacing if spacing > 0 else None
        stream = Stream(device=device, name=name, channels=tuple(channels), sampling_rate_hz=rate,
                        first_time=first, last_time=last, sample_count=count)
        self._sources[stream.id] = _Source(time_path, list(value_paths), count, regular)
        return stream

    def _stims(self, nirs, device: str) -> list[Event]:
        events = []
        for key in _indexed(nirs, "stim"):
            stim = nirs[key]
            if "data" not in stim:
                continue
            name = _text(stim["name"]) if "name" in stim else key
            rows = np.atleast_2d(np.asarray(stim["data"][()], dtype=np.float64))
            if rows.size == 0 or rows.shape[1] < 1:
                continue
            for row in rows:
                duration = float(row[1]) if len(row) > 1 else 0.0
                amplitude = float(row[2]) if len(row) > 2 else None
                description = f"Stim {name}" + (f" ({duration:g} s)" if duration else "")
                if device:
                    description = f"{device}: {description}"
                events.append(Event(time=float(row[0]), category=MARKER, kind="stim", number=amplitude,
                                    text=name, label=name, description=description))
        return events

    # ── samples ───────────────────────────────────────────────────────────

    def read(self, stream_id: str, start: float | None = None, end: float | None = None,
             progress: Progress | None = None) -> StreamData:
        source = self._sources.get(stream_id)
        if source is None:
            raise RecordingError(f"{stream_id} is not a signal stream of this recording.")
        try:
            with self._lock:
                if source.times is None:
                    if source.regular is not None:
                        begin, spacing = source.regular
                        source.times = begin + spacing * np.arange(source.count, dtype=np.float64)
                    else:
                        source.times = _times(self._h5[source.time_path])
                times = source.times
                first = 0 if start is None else int(np.searchsorted(times, start, side="left"))
                last = len(times) if end is None else int(np.searchsorted(times, end, side="right"))
                sets = [self._h5[path] for path in source.value_paths]
                width = sum(s.shape[1] if s.ndim == 2 else 1 for s in sets)
                rows = max(1, SLICE_VALUES // max(1, width))
                parts = []
                for offset in range(first, last, rows):
                    stop = min(last, offset + rows)
                    block = [np.asarray(s[offset:stop]).reshape(stop - offset, -1) for s in sets]
                    parts.append(np.hstack(block).astype(np.float32, copy=False))
                    if progress is not None:
                        progress(min(0.99, (stop - first) / max(1, last - first)))
        except (OSError, KeyError, ValueError) as error:
            raise RecordingError(f"{stream_id} in {self.path.name} can't be read: {error}") from error
        values = np.concatenate(parts) if parts else np.empty((0, width), dtype=np.float32)
        if progress is not None:
            progress(1.0)
        return StreamData(times[first:last], values)

    def close(self) -> None:
        with self._lock:
            self._h5.close()
