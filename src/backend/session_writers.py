"""Where a recording goes: one writer per output format (``OUTPUT_FORMATS``).

``RecordingController`` decides what is recorded (streams, pause, events, the session manifest);
a writer decides how it is stored:

- ``CsvSessionWriter``: a CSV per stream, a markers CSV, the calibration files and the session
  manifest (JSON) next to them;
- ``XdfSessionWriter``: one XDF file (Lab Streaming Layer's format, ``src/recording_io/xdf.py``)
  with a stream per signal stream, an ``Events`` stream (markers, notes, the recorder's events),
  a ``Session`` stream (the manifest as JSON: at start, and completed at stop) and a ``Files``
  stream (calibration files, base64);
- ``Hdf5SessionWriter``: records the XDF file as above (safe if the PC stops), then ``complete``
  (after Stop) builds ``recording_<ts>.h5`` from it (``src/recording_io/hdf5.py``), checks it and
  deletes the XDF file; if building fails the XDF file is kept.

Lifecycle: ``plan`` (the file names, checked by the caller before anything is created) →
``open`` (creates every file, never overwriting one; raises on failure) → ``write_rows`` /
``write_event`` → ``finish`` (closes, with the completed manifest) or ``abort`` (closes and
removes what ``open`` created); then ``complete`` (work after Stop, e.g. building the HDF5 file). ``write_rows`` is called from each stream's recording thread
(one thread per stream); ``write_event`` under the controller's markers lock.
"""
from __future__ import annotations

import base64
import csv
import json
import logging
import socket
import threading
import time
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from src import shared_clock
from src.backend import session_manifest
from src.recording_io import hdf5, xdf

logger = logging.getLogger(__name__)

CSV, XDF, HDF5 = "csv", "xdf", "hdf5"
OUTPUT_FORMATS = (CSV, XDF, HDF5)


@dataclass
class SessionFiles:
    """The files of a session, decided before any is created."""

    paths: list[Path]  # every file the writer creates (checked: unique, none exists)
    stream_files: dict[tuple[str, str], str]  # (device, stream) -> file name (marker streams too)
    markers_file: str
    calibration_files: dict[str, list[str]] = field(default_factory=dict)  # device -> names


class SessionWriter(ABC):
    """Stores one recording in one format."""

    FORMAT = ""

    def __init__(self, folder: Path, prefix: str):
        self.folder = Path(folder)
        self.prefix = prefix  # e.g. "recording_20261102_101500"
        self.created: list[Path] = []

    @abstractmethod
    def plan(self, streams: list, marker_streams: list, calibration_files: list) -> SessionFiles:
        """The files for these ``(device, stream)`` pairs and ``(device, name, bytes)`` files."""

    @abstractmethod
    def open(self, files: SessionFiles, streams: list, calibration_files: list, manifest: dict) -> None:
        """Create every file (mode ``x``); raises ``OSError`` (and others) on failure."""

    @abstractmethod
    def write_rows(self, key: tuple[str, str], rows: list[list]) -> None:
        """``[timestamp, *values]`` rows of a signal stream; raises on failure."""

    @abstractmethod
    def write_event(self, timestamp: float, kind: str, number, name: str) -> None:
        """A marker, note or automatic event."""

    @abstractmethod
    def finish(self, manifest: dict) -> None:
        """Close everything, keeping ``manifest`` (completed: stop time, rows written…)."""

    def needs_completion(self) -> bool:
        """Whether ``complete`` has work to do after Stop."""
        return False

    def complete(self, progress=None) -> None:
        """Work after ``finish`` (``progress(fraction)``); raises on failure (the files stay as they are)."""

    def abort(self) -> None:
        """Close what is open and remove the files ``open`` created."""
        self._close()
        for path in self.created:
            try:
                path.unlink()
            except OSError:
                logger.warning("Could not remove %s", path)
        self.created.clear()

    @abstractmethod
    def _close(self) -> None:
        ...

    def _path(self, suffix: str) -> Path:
        return self.folder / f"{self.prefix}{suffix}"


def make_writer(output_format: str, folder: Path, prefix: str, snirf: bool = False) -> SessionWriter:
    writers = {CSV: CsvSessionWriter, XDF: XdfSessionWriter, HDF5: Hdf5SessionWriter}
    if output_format not in writers:
        raise ValueError(f"Unknown output format {output_format!r} (one of {', '.join(OUTPUT_FORMATS)})")
    if output_format == HDF5:
        return Hdf5SessionWriter(folder, prefix, snirf=snirf)
    return writers[output_format](folder, prefix)


# ── CSV ──────────────────────────────────────────────────────────────────────


class CsvSessionWriter(SessionWriter):
    """A CSV per signal stream, the markers CSV, calibration files and the session JSON."""

    FORMAT = CSV

    def __init__(self, folder: Path, prefix: str):
        super().__init__(folder, prefix)
        self._stream_paths: dict[tuple[str, str], Path] = {}
        self._handles: dict[tuple[str, str], object] = {}
        self._markers = None
        self._manifest_path: Path | None = None
        self._calibration_paths: list[tuple[Path, bytes]] = []

    def plan(self, streams, marker_streams, calibration_files) -> SessionFiles:
        # The file name always includes the stream name. Names are validated when devices
        # are added, but e.g. device "A_B" + stream "C" and device "A" + stream "B_C" still map
        # to one file: the caller's check refuses to start then.
        self._stream_paths = {
            (device.device_name, stream.name): self._path(f"_{device.device_name}_{stream.name}.csv")
            for device, stream in streams
        }
        markers = self._path("_markers.csv")
        self._manifest_path = self._path("_session.json")
        self._calibration_paths = [
            (self._path(f"_{device.device_name}_{name}"), content) for device, name, content in calibration_files
        ]
        stream_files = {key: path.name for key, path in self._stream_paths.items()}
        for device, stream in marker_streams:  # their markers go to the markers CSV
            stream_files[(device.device_name, stream.name)] = markers.name
        calibration_names: dict[str, list[str]] = {}
        for (device, _, _), (path, _) in zip(calibration_files, self._calibration_paths):
            calibration_names.setdefault(device.device_name, []).append(path.name)
        return SessionFiles(
            paths=[*self._stream_paths.values(), markers, self._manifest_path,
                   *(path for path, _ in self._calibration_paths)],
            stream_files=stream_files,
            markers_file=markers.name,
            calibration_files=calibration_names,
        )

    def open(self, files, streams, calibration_files, manifest) -> None:
        for device, stream in streams:
            key = (device.device_name, stream.name)
            path = self._stream_paths[key]
            handle = open(path, "x", newline="", encoding="utf-8")  # 'x': never truncate a file
            self.created.append(path)
            self._handles[key] = handle
            signal_names, _ = stream.get_signals_info()
            csv.writer(handle).writerow(["timestamp"] + list(signal_names))
            handle.flush()
            logger.info("Created output file: %s", path)
        markers = self.folder / files.markers_file
        self._markers = open(markers, "x", newline="", encoding="utf-8")
        self.created.append(markers)
        csv.writer(self._markers).writerow(["timestamp", "type", "number", "name"])
        self._markers.flush()
        logger.info("Created markers file: %s", markers)
        for path, content in self._calibration_paths:
            with open(path, "xb") as handle:
                self.created.append(path)
                handle.write(content)
            logger.info("Saved the calibration file: %s", path)
        # Written now, so it exists even if the app crashes; completed at stop.
        session_manifest.write_new(self._manifest_path, manifest)
        self.created.append(self._manifest_path)
        logger.info("Created session file: %s", self._manifest_path)

    def write_rows(self, key, rows) -> None:
        handle = self._handles[key]
        csv.writer(handle).writerows(rows)
        handle.flush()  # hand the rows to the OS: they survive an app crash

    def write_event(self, timestamp, kind, number, name) -> None:
        if self._markers is not None and not self._markers.closed:
            csv.writer(self._markers).writerow([timestamp, kind, number, name])
            self._markers.flush()

    def finish(self, manifest) -> None:
        self._close()
        if self._manifest_path is not None:
            session_manifest.rewrite(self._manifest_path, manifest)

    def _close(self) -> None:
        for handle in self._handles.values():
            if not handle.closed:
                handle.close()
        self._handles.clear()
        if self._markers is not None and not self._markers.closed:
            self._markers.close()
        self._markers = None


# ── XDF ──────────────────────────────────────────────────────────────────────

# Write a boundary chunk this often, so a reader can go on after a damaged part.
BOUNDARY_INTERVAL_S = 10.0
EVENT_CHANNELS = ("type", "number", "name")


@dataclass
class _XdfStream:
    stream_id: int
    channels: int = 0
    count: int = 0
    first: float | None = None
    last: float | None = None
    warned: bool = False

    def wrote(self, times) -> None:
        if len(times):
            self.count += len(times)
            if self.first is None:
                self.first = float(times[0])
            self.last = float(times[-1])


class XdfSessionWriter(SessionWriter):
    """Everything in one ``<prefix>.xdf``: signals (float32), events, the manifest and files."""

    FORMAT = XDF
    CHANNEL_FORMAT = "float32"

    def __init__(self, folder: Path, prefix: str):
        super().__init__(folder, prefix)
        self.path = self._path(".xdf")
        self._file = None
        self._lock = threading.Lock()
        self._streams: dict[tuple[str, str], _XdfStream] = {}
        self._events = self._session = self._files = None
        self._last_boundary = 0.0

    def plan(self, streams, marker_streams, calibration_files) -> SessionFiles:
        stream_files = {(device.device_name, stream.name): self.path.name
                        for device, stream in [*streams, *marker_streams]}
        names: dict[str, list[str]] = {}
        for device, name, _ in calibration_files:  # inside the file, named as the CSV format names them
            names.setdefault(device.device_name, []).append(f"{self.prefix}_{device.device_name}_{name}")
        return SessionFiles([self.path], stream_files, self.path.name, names)

    def open(self, files, streams, calibration_files, manifest) -> None:
        self._file = open(self.path, "xb")
        self.created.append(self.path)
        out = [xdf.MAGIC, xdf.file_header({
            "writer": "Signal Recorder", "format": session_manifest.FORMAT,
            "format_version": session_manifest.FORMAT_VERSION,
        })]
        next_id = 1
        for device, stream in streams:
            names, details = stream.get_signals_info()
            entry = _XdfStream(next_id, len(names))
            self._streams[(device.device_name, stream.name)] = entry
            out.append(xdf.stream_header(next_id, self._signal_header(device.device_name, stream, names, details)))
            next_id += 1
        self._events = _XdfStream(next_id, len(EVENT_CHANNELS))
        out.append(xdf.stream_header(next_id, self._string_header("Events", "Markers", EVENT_CHANNELS)))
        self._session = _XdfStream(next_id + 1, 1)
        out.append(xdf.stream_header(next_id + 1, self._string_header("Session", "SessionInfo", ("manifest",))))
        now = shared_clock.now()
        out.append(xdf.string_samples(self._session.stream_id, [now], [[self._json(manifest)]]))
        self._session.wrote([now])
        if calibration_files:
            self._files = _XdfStream(next_id + 2, 2)
            out.append(xdf.stream_header(next_id + 2, self._string_header("Files", "Files", ("name", "base64"))))
            rows = [[saved, base64.b64encode(content).decode("ascii")]
                    for (_, _, content), saved in zip(calibration_files, self._calibration_names(files, calibration_files))]
            out.append(xdf.string_samples(self._files.stream_id, [now] * len(rows), rows))
            self._files.wrote([now] * len(rows))
        out.append(xdf.boundary())
        self._file.write(b"".join(out))
        self._file.flush()
        self._last_boundary = time.monotonic()
        logger.info("Created output file: %s", self.path)

    @staticmethod
    def _calibration_names(files: SessionFiles, calibration_files) -> list[str]:
        pending = {device: list(names) for device, names in files.calibration_files.items()}
        return [pending[device.device_name].pop(0) for device, _, _ in calibration_files]

    def write_rows(self, key, rows) -> None:
        entry = self._streams[key]
        times, values = self._arrays(entry, key, rows)
        data = xdf.numeric_samples(entry.stream_id, times, values, self.CHANNEL_FORMAT)
        with self._lock:
            if self._file is None:  # finished already (a thread that was late)
                return
            self._write(data)
            entry.wrote(times)

    def write_event(self, timestamp, kind, number, name) -> None:
        data = xdf.string_samples(self._events.stream_id, [timestamp], [[kind, number, name]])
        with self._lock:
            if self._file is not None:
                self._write(data)
                self._events.wrote([timestamp])

    def finish(self, manifest) -> None:
        with self._lock:
            if self._file is None:
                return
            now = shared_clock.now()
            out = [xdf.string_samples(self._session.stream_id, [now], [[self._json(manifest)]])]
            self._session.wrote([now])
            for entry in [*self._streams.values(), self._events, self._session, self._files]:
                if entry is not None:
                    out.append(xdf.stream_footer(entry.stream_id, entry.first, entry.last, entry.count))
            self._file.write(b"".join(out))
        self._close()
        logger.info("Closed %s", self.path)

    def _close(self) -> None:
        with self._lock:
            if self._file is not None and not self._file.closed:
                self._file.close()
            self._file = None

    def _write(self, data: bytes) -> None:
        """Append a chunk (and now and then a boundary) and hand it to the OS (survives a crash)."""
        if time.monotonic() - self._last_boundary >= BOUNDARY_INTERVAL_S:
            data += xdf.boundary()
            self._last_boundary = time.monotonic()
        self._file.write(data)
        self._file.flush()

    @staticmethod
    def _arrays(entry: _XdfStream, key, rows) -> tuple[np.ndarray, np.ndarray]:
        """Time stamps and values (n, channels): rows with fewer values get NaN, extra values
        are left out (the header has a fixed number of channels)."""
        try:
            block = np.asarray(rows, dtype=np.float64)
        except (ValueError, TypeError):
            block = None
        if block is not None and block.ndim == 2 and block.shape[1] == entry.channels + 1:
            return block[:, 0], block[:, 1:]
        values = np.full((len(rows), entry.channels), np.nan)
        for index, row in enumerate(rows):
            row = list(row[1:entry.channels + 1])
            values[index, :len(row)] = row
            if len(rows[index]) > entry.channels + 1 and not entry.warned:
                entry.warned = True
                logger.warning("%s/%s sends more values than its %d channels; the rest is not saved",
                               *key, entry.channels)
        return np.asarray([row[0] for row in rows], dtype=np.float64), values

    @staticmethod
    def _json(manifest: dict) -> str:
        return json.dumps(manifest, ensure_ascii=False, default=str)

    def _signal_header(self, device: str, stream, names, details) -> ET.Element:
        desc = ET.Element("desc")
        source = ET.SubElement(desc, "signal_recorder")
        ET.SubElement(source, "device").text = device
        ET.SubElement(source, "stream").text = stream.name
        channels = ET.SubElement(desc, "channels")
        for index, name in enumerate(names):
            channel = ET.SubElement(channels, "channel")
            ET.SubElement(channel, "label").text = str(name)
            detail = session_manifest.plain(details[index]) if index < len(details) else None
            if isinstance(detail, dict):
                for field_name in ("unit", "type", "wavelength"):
                    if detail.get(field_name) not in (None, ""):
                        ET.SubElement(channel, field_name).text = str(detail[field_name])
        rate = stream.get_sampling_rate() or 0.0
        return xdf.info_element(self._common_fields(f"{device}:{stream.name}", stream.kind, len(names),
                                                    rate, self.CHANNEL_FORMAT), desc)

    def _string_header(self, name: str, kind: str, channel_labels) -> ET.Element:
        desc = ET.Element("desc")
        channels = ET.SubElement(desc, "channels")
        for label in channel_labels:
            ET.SubElement(ET.SubElement(channels, "channel"), "label").text = label
        return xdf.info_element(self._common_fields(name, kind, len(channel_labels), 0.0, xdf.STRING), desc)

    def _common_fields(self, name, kind, channels, rate, channel_format) -> dict:
        return {
            "name": name,
            "type": kind,
            "channel_count": channels,
            "nominal_srate": repr(float(rate)),
            "channel_format": channel_format,
            "source_id": f"{self.prefix}:{name}",
            "created_at": repr(shared_clock.now()),
            "hostname": socket.gethostname(),
        }


# ── HDF5 ─────────────────────────────────────────────────────────────────────


class Hdf5SessionWriter(XdfSessionWriter):
    """XDF while recording; ``complete`` builds ``<prefix>.h5`` from it and deletes the XDF file."""

    FORMAT = HDF5

    def __init__(self, folder: Path, prefix: str, snirf: bool = False):
        super().__init__(folder, prefix)
        self.h5_path = self._path(hdf5.SUFFIX)
        self.snirf = snirf  # also a SNIRF group for each fNIRS device

    def plan(self, streams, marker_streams, calibration_files) -> SessionFiles:
        files = super().plan(streams, marker_streams, calibration_files)
        files.paths.append(self.h5_path)  # it must not exist either
        return files

    def needs_completion(self) -> bool:
        return self.path.is_file()

    def complete(self, progress=None) -> None:
        # Checked: every stream, event and file (and SNIRF group).
        hdf5.build_from_xdf(self.path, self.h5_path, progress, snirf=self.snirf)
        self.path.unlink()
        logger.info("Built %s (and removed %s)", self.h5_path, self.path.name)

