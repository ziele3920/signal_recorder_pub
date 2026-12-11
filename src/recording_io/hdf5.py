"""The recorder's HDF5 file (``recording_<date>_<time>.h5``): its layout, and building it from the
session's XDF file (the recorder records XDF and builds the HDF5 file at Stop).

Layout (``signal_recorder.hdf5``, version 1; strings UTF-8)::

    /                              attrs: format, format_version, writer, manifest (JSON: the
                                   session manifest, as recording_<ts>_session.json of CSV output)
    /streams/<device>/<stream>/    a signal stream; attrs: device, stream, sampling_rate_hz,
                                   channel_names, units, channel_details (JSON list, one per channel)
        time    float64 (n,)       time stamps on the shared clock (the CSVs' timestamp column)
        values  float32 (n, ch)    one column per channel
    /events/                       markers, notes and the recorder's events (the markers CSV's rows)
        time float64 (n,), type str (n,), number float64 (n,; NaN: none), name str (n,)
    /files/<name>                  uint8: a calibration file's bytes (e.g. the C23's …_calib.txt)

Datasets are chunked and compressed (shuffle + gzip: readable by any HDF5 tool, MATLAB too).

With ``snirf=True`` the file is also a SNIRF file (version 1.1, https://github.com/fNIRS/snirf):
``/formatVersion`` and a ``/nirs`` group (``/nirs1``, ``/nirs2``… for several devices) for each
device whose info has an ``fnirs_probe`` (``BaseDevice.get_device_info``): ``metaDataTags``,
``probe`` (wavelengths, source/detector positions and labels), ``data1`` (the light intensities:
``dataType`` 1, one ``measurementList`` per channel as CortiView writes them), ``data2`` (HbO/HbR,
``dataType`` 99999 with ``dataTypeLabel``, if recorded) and a ``stim`` group per marker name;
times in seconds from the recording's start. SNIRF tools (Homer3, MNE's read_raw_snirf, the
``snirf`` validator) want the name to end with ``.snirf``: open a copy or rename it.

``python -m src.recording_io.hdf5 [--snirf] FILE.xdf`` builds the HDF5 file of an XDF the recorder kept.
"""
from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

import h5py
import numpy as np

from src.recording_io import xdf

FORMAT = "signal_recorder.hdf5"
FORMAT_VERSION = 1
SUFFIX = ".h5"
COMPRESSION = dict(compression="gzip", compression_opts=4, shuffle=True)
CHUNK_VALUES = 64 * 1024  # values per dataset chunk (about 256 kB of float32)
_STR = h5py.string_dtype("utf-8")


class BuildError(Exception):
    """The HDF5 file could not be built (the XDF file is left as it is)."""


def _manifest_of(path: Path, scanned: xdf.ScannedFile) -> dict:
    session = next((s for s in scanned.streams.values() if s.name == "Session"), None)
    if session is None:
        raise BuildError(f"{path.name} has no session details: not a Signal Recorder XDF file.")
    _, rows = xdf.read_strings(path, session)
    for row in reversed(rows):
        try:
            manifest = json.loads(row[0])
        except (ValueError, IndexError):
            continue
        if isinstance(manifest, dict):
            return manifest
    raise BuildError(f"The session details in {path.name} can't be read.")


def build_from_xdf(xdf_path, h5_path=None, progress=None, snirf: bool = False) -> Path:
    """Build the HDF5 file of a recorder XDF file and check it (every stream's sample count, the
    events, the files; with ``snirf``, also a SNIRF group per fNIRS device); returns its path. Written to ``<name>.h5.part`` first and renamed when
    complete, so a half-built file never has the final name. Raises ``BuildError``."""
    xdf_path = Path(xdf_path)
    h5_path = Path(h5_path) if h5_path else xdf_path.with_suffix(SUFFIX)
    if h5_path.exists():
        raise BuildError(f"{h5_path.name} already exists; not overwriting it.")
    part = h5_path.with_name(h5_path.name + ".part")
    try:
        scanned = xdf.scan(xdf_path)
        manifest = _manifest_of(xdf_path, scanned)
        counts = _write(xdf_path, part, scanned, manifest, h5_path.name, progress, snirf)
        _check(part, counts)
        os.replace(part, h5_path)
    except BuildError:
        _remove(part)
        raise
    except Exception as error:  # h5py, disk full, a damaged XDF…
        _remove(part)
        raise BuildError(f"Could not build {h5_path.name}: {error}") from error
    return h5_path


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _write(xdf_path: Path, part: Path, scanned: xdf.ScannedFile, manifest: dict, file_name: str,
           progress, snirf: bool = False) -> dict:
    """Write everything into ``part``; returns what was written (for the check)."""
    by_name = {stream.name: stream for stream in scanned.streams.values()}
    signal_streams = []
    for device in manifest.get("devices") or []:
        for entry in device.get("streams") or []:
            if entry.get("kind", "signals") != "signals":
                continue
            stream = by_name.get(f"{device.get('name')}:{entry.get('name')}")
            if stream is not None and stream.channel_format in xdf.NUMERIC_FORMATS:
                signal_streams.append((device, entry, stream))
    total = max(1, sum(len(stream.chunks) for _, _, stream in signal_streams))
    done = 0
    counts = {"streams": {}, "events": 0, "files": 0, "snirf": {}}
    # The manifest as the HDF5 file's: its files are this one.
    manifest = json.loads(json.dumps(manifest))
    manifest["output_format"] = "hdf5"
    manifest["markers_file"] = file_name
    for device in manifest.get("devices") or []:
        for entry in device.get("streams") or []:
            entry["file"] = file_name
    with h5py.File(part, "w") as h5:
        h5.attrs["format"] = FORMAT
        h5.attrs["format_version"] = FORMAT_VERSION
        h5.attrs["writer"] = "Signal Recorder"
        h5.attrs["manifest"] = json.dumps(manifest, ensure_ascii=False)
        streams_group = h5.create_group("streams")
        for device, entry, stream in signal_streams:
            group = streams_group.require_group(str(device["name"])).create_group(str(entry["name"]))
            channels = stream.channel_count
            names = [c.get("label", f"ch{i + 1}") for i, c in enumerate(stream.channels())][:channels]
            details = [c.get("details") or {} for c in entry.get("channels") or []]
            group.attrs["device"] = str(device["name"])
            group.attrs["stream"] = str(entry["name"])
            group.attrs["sampling_rate_hz"] = float(entry.get("sampling_rate_hz") or stream.nominal_srate or 0.0)
            group.attrs.create("channel_names", names, dtype=_STR)
            group.attrs.create("units", [str(d.get("unit") or "") for d in details][:channels]
                               + [""] * max(0, channels - len(details)), dtype=_STR)
            group.attrs["channel_details"] = json.dumps(details, ensure_ascii=False, default=str)
            rows = max(1, CHUNK_VALUES // max(1, channels))
            time_set = group.create_dataset("time", shape=(0,), maxshape=(None,), dtype="f8",
                                            chunks=(max(1, CHUNK_VALUES // 2),), **COMPRESSION)
            value_set = group.create_dataset("values", shape=(0, channels), maxshape=(None, channels), dtype="f4",
                                             chunks=(rows, max(1, channels)), **COMPRESSION)
            count, last = 0, 0.0
            for content in xdf.read_chunks(xdf_path, stream):
                times, values = xdf.decode_numeric(content, channels, stream.channel_format, stream.nominal_srate, last)
                if len(times):
                    time_set.resize((count + len(times),))
                    value_set.resize((count + len(times), channels))
                    time_set[count:] = times
                    value_set[count:] = values
                    count += len(times)
                    last = float(times[-1])
                done += 1
                if progress is not None:
                    progress(min(0.99, done / total))
            counts["streams"][f"{device['name']}/{entry['name']}"] = count
        events = by_name.get("Events")
        times, rows = xdf.read_strings(xdf_path, events) if events is not None else ([], [])
        rows = [(list(row) + ["", "", ""])[:3] for row in rows]
        group = h5.create_group("events")
        group.create_dataset("time", data=np.asarray(times, dtype="f8"))
        group.create_dataset("type", data=[row[0] for row in rows], dtype=_STR)
        group.create_dataset("number", data=np.asarray([_number(row[1]) for row in rows], dtype="f8"))
        group.create_dataset("name", data=[row[2] for row in rows], dtype=_STR)
        counts["events"] = len(rows)
        files = by_name.get("Files")
        group = h5.create_group("files")
        if files is not None:
            for name, content in (row for row in xdf.read_strings(xdf_path, files)[1] if len(row) >= 2):
                group.create_dataset(name, data=np.frombuffer(base64.b64decode(content), dtype=np.uint8))
                counts["files"] += 1
        if snirf:
            counts["snirf"] = write_snirf(h5, manifest)
    if progress is not None:
        progress(1.0)
    return counts


def _scalar_str(group, name: str, value) -> None:
    group.create_dataset(name, data=str(value), dtype=_STR)


def _scalar_int(group, name: str, value: int) -> None:
    group.create_dataset(name, data=np.int32(value))


def write_snirf(h5: h5py.File, manifest: dict) -> dict:
    """SNIRF groups for every device with an ``fnirs_probe`` whose stream is in ``h5``; returns
    ``{group name: measurement count}``. Devices without a probe are left out."""
    probes = []
    for device in manifest.get("devices") or []:
        probe = (device.get("info") or {}).get("fnirs_probe")
        stream = f"streams/{device.get('name')}/{(probe or {}).get('stream')}"
        if isinstance(probe, dict) and stream in h5:
            probes.append((device, probe, h5[stream]))
    if not probes:
        return {}
    clock = (manifest.get("clock") or {}).get("at_start") or {}
    start = float(clock.get("shared") or 0.0)
    started = str(manifest.get("started_at") or "")
    date, _, rest = started.partition("T")
    session = manifest.get("session") or {}
    h5.create_dataset("formatVersion", data="1.1", dtype=_STR)
    written = {}
    events = h5.get("events")
    for number, (device, probe, stream) in enumerate(probes, start=1):
        name = "nirs" if len(probes) == 1 else f"nirs{number}"
        nirs = h5.create_group(name)
        tags = nirs.create_group("metaDataTags")
        for key, value in (("SubjectID", session.get("subject") or "unknown"), ("MeasurementDate", date or "unknown"),
                           ("MeasurementTime", rest or "unknown"), ("LengthUnit", probe.get("length_unit") or "mm"),
                           ("TimeUnit", "s"), ("FrequencyUnit", "Hz"),
                           ("ManufacturerName", (device.get("info") or {}).get("manufacturer") or ""),
                           ("Model", (device.get("info") or {}).get("model") or ""),
                           ("SerialNumber", (device.get("info") or {}).get("serial_number") or ""),
                           ("AppName", "Signal Recorder"), ("DeviceName", device.get("name") or "")):
            _scalar_str(tags, key, value)
        wavelengths = [float(w) for w in probe.get("wavelengths") or []]
        _write_probe(nirs.create_group("probe"), probe, wavelengths)
        time = stream["time"]
        names = [str(n) for n in stream.attrs["channel_names"]]
        units = [str(u) for u in stream.attrs["units"]]
        channels = probe.get("channels") or {}
        count = 0
        for index, kinds in enumerate((("intensity",), ("hbo", "hbr")), start=1):
            columns = [i for i, n in enumerate(names) if (channels.get(n) or {}).get("kind") in kinds]
            if not columns:
                continue
            data = nirs.create_group(f"data{index}")
            data.create_dataset("time", data=time[:] - start)
            _copy_columns(stream["values"], columns, data)
            for position, column in enumerate(columns, start=1):
                channel = channels[names[column]]
                entry = data.create_group(f"measurementList{position}")
                _scalar_int(entry, "sourceIndex", channel["source"])
                _scalar_int(entry, "detectorIndex", channel["detector"])
                wavelength = channel.get("wavelength")
                _scalar_int(entry, "wavelengthIndex", wavelengths.index(float(wavelength)) + 1
                            if wavelength is not None and float(wavelength) in wavelengths else 1)
                if channel["kind"] == "intensity":
                    _scalar_int(entry, "dataType", 1)  # continuous-wave amplitude
                else:
                    _scalar_int(entry, "dataType", 99999)  # processed
                    _scalar_str(entry, "dataTypeLabel", "HbO" if channel["kind"] == "hbo" else "HbR")
                _scalar_int(entry, "dataTypeIndex", 1)
                if units[column]:
                    _scalar_str(entry, "dataUnit", units[column])
                count += 1
        _write_stims(nirs, events, start)
        written[name] = count
    return written


def _write_probe(group, probe: dict, wavelengths: list[float]) -> None:
    group.create_dataset("wavelengths", data=np.asarray(wavelengths, dtype="f8"))
    for kind, key in (("source", "sources"), ("detector", "detectors")):
        optodes = probe.get(key) or []
        for dims in (2, 3):
            positions = [list(o.get(f"pos{dims}d") or [])[:dims] for o in optodes]
            if positions and all(len(p) == dims for p in positions):
                group.create_dataset(f"{kind}Pos{dims}D", data=np.asarray(positions, dtype="f8"))
        group.create_dataset(f"{kind}Labels", data=[str(o.get("label") or "") for o in optodes], dtype=_STR)


def _copy_columns(values, columns: list[int], data) -> None:
    """``dataTimeSeries`` (float64, as SNIRF readers expect) from some columns of ``values``, in slices."""
    rows = values.shape[0]
    target = data.create_dataset("dataTimeSeries", shape=(rows, len(columns)), dtype="f8",
                                 chunks=(max(1, min(rows, CHUNK_VALUES // max(1, len(columns)))), len(columns))
                                 if rows else None, **(COMPRESSION if rows else {}))
    step = max(1, 4 * CHUNK_VALUES // max(1, values.shape[1]))
    for offset in range(0, rows, step):
        target[offset:offset + step] = values[offset:offset + step][:, columns]


def _write_stims(nirs, events, start: float) -> None:
    """A stim group per marker name: rows of onset (s from the start), duration 0, amplitude 1."""
    if events is None or not len(events["time"]):
        return
    times, kinds, names = events["time"][:], events["type"].asstr()[:], events["name"].asstr()[:]
    numbers = events["number"][:]
    by_name: dict[str, list[float]] = {}
    for time, kind, name, number in zip(times, kinds, names, numbers):
        if kind not in ("marker", "device_marker"):
            continue
        label = name or (str(int(number)) if np.isfinite(number) else kind)
        by_name.setdefault(label, []).append(float(time) - start)
    for index, (label, onsets) in enumerate(by_name.items(), start=1):
        stim = nirs.create_group(f"stim{index}")
        _scalar_str(stim, "name", label)
        stim.create_dataset("data", data=np.asarray([[onset, 0.0, 1.0] for onset in onsets], dtype="f8"))


def _number(text: str) -> float:
    try:
        return float(text)
    except (TypeError, ValueError):
        return float("nan")


def _check(path: Path, counts: dict) -> None:
    """Open the built file again: everything written must be there."""
    with h5py.File(path, "r") as h5:
        if h5.attrs.get("format") != FORMAT:
            raise BuildError("the built file has no format mark")
        for key, count in counts["streams"].items():
            device, stream = key.split("/", 1)
            group = h5["streams"][device][stream]
            if group["time"].shape[0] != count or group["values"].shape[0] != count:
                raise BuildError(f"{device} › {stream}: {group['time'].shape[0]} of {count} samples in the file")
        if h5["events"]["time"].shape[0] != counts["events"]:
            raise BuildError("not every event is in the file")
        if len(h5["files"]) != counts["files"]:
            raise BuildError("not every calibration file is in the file")
        for name, count in counts.get("snirf", {}).items():
            lists = [key for data in ("data1", "data2") if data in h5[name]
                     for key in h5[name][data] if key.startswith("measurementList")]
            if len(lists) != count:
                raise BuildError(f"the SNIRF group {name} is incomplete")


def is_recorder_hdf5(path) -> bool:
    try:
        if not h5py.is_hdf5(str(path)):
            return False
        with h5py.File(path, "r") as h5:
            return h5.attrs.get("format") == FORMAT
    except OSError:
        return False


def main(argv: list[str]) -> int:
    snirf = "--snirf" in argv
    argv = [arg for arg in argv if arg != "--snirf"]
    if len(argv) != 1:
        print("Usage: python -m src.recording_io.hdf5 [--snirf] recording_<date>_<time>.xdf", file=sys.stderr)
        return 2
    try:
        path = build_from_xdf(argv[0], progress=lambda f: print(f"\r{f:5.0%}", end="", flush=True), snirf=snirf)
    except BuildError as error:
        print(f"\n{error}", file=sys.stderr)
        return 1
    print(f"\nBuilt {path} (the .xdf is kept; delete it when no longer needed)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
