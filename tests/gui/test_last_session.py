"""The last recording of a configuration, read from the session manifests in its folder."""

import json
from datetime import datetime

import pytest

from src.gui.services import last_session as ls


def write(folder, stamp, preset, *, stopped=True, duration=95.0, files=("DATA",), extra=None):
    names = [f"recording_{stamp}_Dev_{stream}.csv" for stream in files]
    for name in names:
        (folder / name).write_text("timestamp\n", encoding="utf-8")
    markers = f"recording_{stamp}_markers.csv"
    (folder / markers).write_text("timestamp\n", encoding="utf-8")
    manifest = {
        "session": {"preset": preset},
        "started_at": f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[9:11]}:{stamp[11:13]}:00.000+02:00",
        "stopped_at": "2026-10-18T15:00:00+02:00" if stopped else None,
        "duration_s": duration if stopped else None,
        "markers_file": markers,
        "devices": [{"streams": [{"file": name} for name in names]}],
        **(extra or {}),
    }
    path = folder / f"recording_{stamp}_session.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return path


def test_the_newest_recording_of_this_configuration(tmp_path):
    write(tmp_path, "20261017_100000", "Lab")
    write(tmp_path, "20261018_140200", "Lab", duration=760.0, files=("EEG", "OPTICS"))
    write(tmp_path, "20261019_090000", "Other")  # newer, but not Lab
    session = ls.last_session(tmp_path, "Lab")
    assert session.started_at == datetime.fromisoformat("2026-10-18T14:02:00.000+02:00")
    assert (session.duration_s, session.files) == (760.0, 4)  # 2 streams, markers, manifest
    assert session.summary() == "Last recorded 18 Oct 2026, 14:02 · 12 min 40 s · 4 files"


def test_not_stopped_cleanly_missing_files_and_unreadable_manifests(tmp_path):
    path = write(tmp_path, "20261018_140200", "Łódź lab", stopped=False)  # non-ASCII name, as written
    (tmp_path / "recording_20261018_140200_Dev_DATA.csv").unlink()  # moved away
    (tmp_path / "recording_20261019_000000_session.json").write_text("{broken", encoding="utf-8")
    session = ls.last_session(tmp_path, "Łódź lab")
    assert session.duration_s is None and session.files == 2
    assert session.summary().endswith("· not stopped cleanly · 2 files")
    assert path.exists()


def test_nothing_recorded(tmp_path):
    assert ls.last_session(tmp_path / "missing", "Lab") is None
    assert ls.last_session(tmp_path, "Lab") is None
    write(tmp_path, "20261018_140200", "Lab (copy)")  # a name containing this one is not it
    assert ls.last_session(tmp_path, "Lab") is None


def test_a_new_recording_is_seen_at_once(tmp_path):
    write(tmp_path, "20261018_140200", "Lab")
    assert ls.last_session(tmp_path, "Lab").started_at.day == 18
    write(tmp_path, "20261019_080000", "Lab")  # changes the folder, so the cached answer is replaced
    assert ls.last_session(tmp_path, "Lab").started_at.day == 19


def test_one_file():
    session = ls.LastSession(datetime(2026, 10, 1, 9, 5), 3.0, 1)
    assert session.summary() == "Last recorded 1 Oct 2026, 09:05 · 3 s · 1 file"
