"""Session manifest: ``recording_<ts>_session.json`` next to a recording's CSV files.

It records what the CSV files alone don't say: the app version, each device's
plugin, settings, hardware facts (``BaseDevice.get_device_info``) and
calibration result, and each stream's file, sampling rate and channels with
their details (units, wavelengths, gains, as the plugin describes them). A pair
of clock readings taken together converts the CSV timestamps (shared clock,
see docs/signal_synchronization.md) to wall-clock time:
``unix_time = t - clock.at_start.shared + clock.at_start.unix``.

``RecordingController`` writes it when a recording starts, so it exists even if
the app crashes, and completes it when the recording stops (``stopped_at``,
duration, rows written per stream). ``stopped_at: null`` means the recording
did not stop cleanly.
"""

import dataclasses
import functools
import json
import logging
import os
import platform
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from src import shared_clock
from src.backend.device_ipc import DeviceSpec
from src.plugins.devices.base_device import BaseDevice

logger = logging.getLogger(__name__)

FORMAT = "signal_recorder.session"
FORMAT_VERSION = 1
APP_NAME = "Signal Recorder"
REPO_ROOT = Path(__file__).resolve().parents[2]
# Written by tools/make_package.py: the commit a copied package was made from (no git there)
PACKAGE_VERSION_FILE = "package_version.txt"


def plain(value: Any) -> Any:
    """A JSON-friendly copy of ``value`` (dataclasses become dicts, unknown types strings)."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return plain(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if hasattr(value, "item"):  # numpy scalars
        try:
            return plain(value.item())
        except Exception:
            pass
    return str(value)


@functools.lru_cache(maxsize=1)
def app_info() -> dict:
    """The app's version (git commit, "-dirty" with local changes) and runtime."""
    return {
        "name": APP_NAME,
        "version": _git_version(),
        "python": platform.python_version(),
        "platform": platform.platform(),
    }


def _git_version(root: Path = REPO_ROOT) -> Optional[str]:
    """The git commit, else (a package copied without git) the commit it was made from."""
    try:
        result = subprocess.run(
            ["git", "describe", "--always", "--dirty", "--abbrev=12"],
            cwd=root, capture_output=True, text=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        version = result.stdout.strip()
        if result.returncode == 0 and version:
            return version
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        version = (root / PACKAGE_VERSION_FILE).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return f"{version} (package)" if version else None


def clock_reading() -> dict:
    """The shared clock and the wall clock, read together."""
    return {"shared": shared_clock.now(), "unix": time.time()}


def new_manifest(
    started_at: datetime,
    devices: list[tuple[BaseDevice, dict[str, str]]],
    markers_file: str,
    session_info: Optional[dict] = None,
    calibration_files: Optional[dict[str, list[str]]] = None,
    output_format: str = "csv",
) -> dict:
    """The manifest of a recording that is starting.

    Args:
        started_at: Local start time (also in the file names).
        devices: Each recorded device with ``{stream name: file name}`` (CSV: the stream's
            CSV, or the markers CSV for a marker stream; XDF: the one file).
        markers_file: File name of the session's markers (the markers CSV, or the XDF file).
        session_info: Extra facts from the caller, e.g. ``{"preset": name}``.
        calibration_files: Device name -> the calibration files saved with the recording.
        output_format: How the recording is stored ("csv" or "xdf").
    """
    calibration_files = calibration_files or {}
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "app": app_info(),
        "session": plain(session_info or {}),
        "started_at": started_at.astimezone().isoformat(timespec="milliseconds"),
        "stopped_at": None,
        "duration_s": None,
        "paused_s": None,
        "clock": {"name": shared_clock.NAME, "at_start": clock_reading(), "at_stop": None},
        "output_format": output_format,
        "markers_file": markers_file,
        "devices": [
            device_entry(device, files, calibration_files.get(device.device_name, []))
            for device, files in devices
        ],
    }


def device_entry(device: BaseDevice, files: dict[str, str], calibration_files: list[str] = ()) -> dict:
    """One device: plugin, settings, hardware facts, calibration (and its saved files) and streams."""
    spec = getattr(device, "spec", None)
    if isinstance(spec, DeviceSpec):  # a device in a worker process (DeviceProxy)
        plugin = {"directory": spec.directory_name, "class": spec.class_name}
        settings = plain(spec.init_kwargs)
    else:
        plugin = {"module": type(device).__module__, "class": type(device).__name__}
        settings = None
    try:
        info = plain(device.get_device_info())
    except Exception:
        logger.exception("[%s] get_device_info failed", device.device_name)
        info = {}
    report = device.get_calibration_report()
    if isinstance(report, dict):
        # The channel map picture can be large, and the files are saved next to it.
        report = plain({key: value for key, value in report.items() if key not in ("picture_svg", "files")})
    return {
        "name": device.device_name,
        "plugin": plugin,
        "settings": settings,
        "info": info,
        "requires_calibration": bool(device.requires_calibration),
        "calibrated": bool(device.is_calibrated()),
        "calibration": report,
        "calibration_files": list(calibration_files),
        "streams": [
            stream_entry(stream, files[stream.name])
            for stream in device.get_streams().values()
            if stream.name in files
        ],
    }


def stream_entry(stream, file_name: str) -> dict:
    names, details = stream.get_signals_info()
    channels = []
    for index, name in enumerate(names):
        channel = {"name": name}
        detail = details[index] if index < len(details) else None
        if detail is not None and detail != name:
            channel["details"] = plain(detail)
        channels.append(channel)
    return {
        "name": stream.name,
        "kind": stream.kind,
        "file": file_name,
        "sampling_rate_hz": stream.get_sampling_rate(),
        "channels": channels,
        "rows_written": None,
        "first_timestamp": None,
        "last_timestamp": None,
    }


def write_new(path: Path, manifest: dict) -> None:
    """Create the manifest file; never overwrites one (mode ``x``)."""
    with open(path, "x", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2, ensure_ascii=False, default=str)
        handle.write("\n")


def rewrite(path: Path, manifest: dict, attempts: int = 5) -> bool:
    """Replace the manifest file atomically (temporary file + ``os.replace``).

    Windows refuses the replace while another program has the file open, so it
    is retried briefly. Returns False (and logs) if it could not be written.
    """
    temporary = path.with_name(path.name + ".tmp")
    try:
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(manifest, handle, indent=2, ensure_ascii=False, default=str)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        for attempt in range(attempts):
            try:
                os.replace(temporary, path)
                return True
            except PermissionError:
                if attempt == attempts - 1:
                    raise
                time.sleep(0.1)
    except OSError as exc:
        logger.error("Could not complete the session file %s: %s", path, exc)
        try:
            temporary.unlink()
        except OSError:
            pass
    return False
