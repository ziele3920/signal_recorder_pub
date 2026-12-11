"""The last recording made with a configuration, from the session manifests in its folder.

Each recording leaves ``recording_<ts>_session.json`` in the output directory
(``src/backend/session_manifest.py``), or holds it in ``recording_<ts>.xdf``
(XDF output: read with ``src.recording_io.signal_recorder_xdf.session_manifest``), or in
``recording_<ts>.h5`` (HDF5 output: ``signal_recorder_hdf5.session_manifest``);
its ``session.preset`` names the configuration. Several configurations may share a folder, so the newest
manifest *of this configuration* counts. Unreadable manifests are skipped:
this is only shown, never relied on.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from src.recording_io.signal_recorder import session_prefix
from src.recording_io.signal_recorder_hdf5 import session_manifest as hdf5_manifest
from src.recording_io.signal_recorder_xdf import session_manifest
from src.ui_common.formatting import format_length

MANIFEST_GLOB = "recording_*_session.json"
XDF_GLOB = "recording_*.xdf"
HDF5_GLOB = "recording_*.h5"
# Look at most at this many of the newest manifests (a folder can hold years of them).
MAX_MANIFESTS = 300

# (folder, its modification time, preset) -> result; a new recording changes the folder's time.
_cache: dict[tuple[str, int, str], "LastSession | None"] = {}


@dataclass(frozen=True)
class LastSession:
    started_at: datetime
    duration_s: float | None  # None: it did not stop cleanly
    files: int

    def summary(self) -> str:
        """E.g. ``Last recorded 18 Oct 2026, 14:02 · 12 min 40 s · 5 files``."""
        when = f"Last recorded {self.started_at.day} {self.started_at:%b %Y, %H:%M}"
        if self.duration_s is None:
            length = "not stopped cleanly"
        else:
            length = format_length(self.duration_s)
        files = f"{self.files} file" if self.files == 1 else f"{self.files} files"
        return f"{when} · {length} · {files}"


def last_session(output_dir: str | Path, preset_name: str) -> LastSession | None:
    """The newest recording of ``preset_name`` in ``output_dir``, or None."""
    folder = Path(output_dir)
    try:
        key = (str(folder.resolve()), folder.stat().st_mtime_ns, preset_name)
    except OSError:
        return None  # no folder yet: nothing recorded
    if key not in _cache:
        _cache[key] = _find(folder, preset_name)
    return _cache[key]


def _find(folder: Path, preset_name: str) -> LastSession | None:
    try:
        found = [*folder.glob(MANIFEST_GLOB), *folder.glob(XDF_GLOB), *folder.glob(HDF5_GLOB)]
    except OSError:
        return None
    manifests = sorted(found, key=lambda p: (session_prefix(p) or "", p.name), reverse=True)[:MAX_MANIFESTS]
    # The preset's name as it appears in the file (written with ensure_ascii=False),
    # to skip other configurations' manifests without parsing them.
    quoted = json.dumps(preset_name, ensure_ascii=False)
    for path in manifests:
        try:
            if path.suffix.lower() in (".xdf", ".h5"):
                read = session_manifest if path.suffix.lower() == ".xdf" else hdf5_manifest
                manifest = read(path, preset_name)
                if manifest is None:
                    continue
            else:
                raw = path.read_text(encoding="utf-8")
                if quoted not in raw:
                    continue
                manifest = json.loads(raw)
            if (manifest.get("session") or {}).get("preset") != preset_name:
                continue
            started_at = datetime.fromisoformat(manifest["started_at"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        duration = manifest.get("duration_s") if manifest.get("stopped_at") else None
        return LastSession(
            started_at=started_at,
            duration_s=float(duration) if isinstance(duration, (int, float)) else None,
            files=_count_files(folder, manifest, path),
        )
    return None


def _count_files(folder: Path, manifest: dict, manifest_path: Path) -> int:
    """The session's files that exist: its stream CSVs, markers CSV and the manifest (or the XDF file)."""
    names = {manifest_path.name}
    if manifest.get("markers_file"):
        names.add(str(manifest["markers_file"]))
    for device in manifest.get("devices") or []:
        for stream in device.get("streams") or []:
            if stream.get("file"):
                names.add(str(stream["file"]))
    return sum(1 for name in names if (folder / name).is_file())
