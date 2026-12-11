"""Tests for tools/make_package.py: the zip copied to a PC without git."""

import shutil
import zipfile
from pathlib import Path

import pytest

from tools import make_package

REPO = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


def test_the_package_has_the_app_and_the_local_setup_but_no_cortiview():
    files = make_package.package_files(REPO)
    for needed in ("run.bat", "run_gui.py", "run_viewer.bat", "run_viewer.py", "src/viewer/app.py",
                   "src/recording_io/registry.py", "src/ui_common/theme.py", "requirements.txt", "src/gui/app.py",
                   "src/plugins/devices/devices.cfg"):
        assert needed in files
    assert not any(path.startswith((".venv/", ".runtime/", "recordings/", "logs/", "dist/", ".git/", "external/"))
                   for path in files)
    if (REPO / "config/presets.local.json").is_file():
        assert "config/presets.local.json" in files
    assert not any(path.startswith("local/") and not path.startswith("local/experiments/") for path in files)
    # Unzipped e.g. into C:\Users\<name>\Downloads\signal_recorder_<date>\signal_recorder\
    assert max(len(path) for path in files) < 150


@pytest.mark.slow
def test_the_zip(tmp_path):
    out = tmp_path / "package.zip"
    assert make_package.main(["--out", str(out)]) == 0
    with zipfile.ZipFile(out) as archive:
        names = archive.namelist()
        assert all(name.startswith("signal_recorder/") for name in names)
        assert "signal_recorder/run.bat" in names
        assert archive.read("signal_recorder/package_version.txt").decode().strip() == make_package.version(REPO)
        # run.bat keeps its CRLF line endings
        assert b"\r\n" in archive.read("signal_recorder/run.bat")
        assert b"\r\n" in archive.read("signal_recorder/run_viewer.bat")
