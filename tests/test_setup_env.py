"""Tests for run.bat and its package installer tools/setup_env.py."""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import setup_env

REPO = Path(__file__).resolve().parent.parent


def _make_root(tmp_path: Path) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "requirements.txt").write_text("numpy\n", encoding="utf-8")
    return tmp_path


def _make_venv(tmp_path: Path) -> Path:
    scripts = tmp_path / "venv" / "Scripts"
    scripts.mkdir(parents=True)
    return scripts / "python.exe"


def test_stamp_changes_with_the_requirements(tmp_path):
    root = _make_root(tmp_path)
    first = setup_env.install_stamp(root)
    assert setup_env.install_stamp(root) == first

    (root / "requirements.txt").write_text("numpy\npandas\n", encoding="utf-8")
    second = setup_env.install_stamp(root)
    assert second != first

    (root / "requirements.txt").unlink()
    assert setup_env.install_stamp(root) != second


def test_needs_install_until_stamp_matches(tmp_path):
    venv = tmp_path / "venv"
    venv.mkdir()
    assert setup_env.needs_install(venv, "abc")
    (venv / setup_env.STAMP_NAME).write_text("abc\n", encoding="utf-8")
    assert not setup_env.needs_install(venv, "abc")
    assert setup_env.needs_install(venv, "def")


def test_install_commands_install_the_requirements():
    assert setup_env.install_commands("uv.exe", "py.exe") == [
        ["uv.exe", "pip", "install", "--python", "py.exe", "-r", "requirements.txt"]]


def test_main_installs_once_then_skips(tmp_path, monkeypatch):
    root = _make_root(tmp_path)
    python = _make_venv(tmp_path)
    calls = []

    def fake_run(command, cwd):
        calls.append((command, cwd))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(setup_env.subprocess, "run", fake_run)
    argv = ["--uv", "uv.exe", "--root", str(root), "--python", str(python)]

    assert setup_env.main(argv) == 0
    assert [command for command, _ in calls] == setup_env.install_commands("uv.exe", str(python))
    assert all(cwd == root for _, cwd in calls)

    calls.clear()
    assert setup_env.main(argv) == 0
    assert calls == []

    (root / "requirements.txt").write_text("numpy\nscipy\n", encoding="utf-8")
    assert setup_env.main(argv) == 0
    assert len(calls) == 1


def test_failed_install_is_retried_next_start(tmp_path, monkeypatch):
    root = _make_root(tmp_path)
    python = _make_venv(tmp_path)
    returncodes = iter([3, 0])
    monkeypatch.setattr(
        setup_env.subprocess, "run", lambda command, cwd: SimpleNamespace(returncode=next(returncodes))
    )
    argv = ["--uv", "uv.exe", "--root", str(root), "--python", str(python)]

    assert setup_env.main(argv) == 3
    assert not (python.parent.parent / setup_env.STAMP_NAME).exists()
    assert setup_env.main(argv) == 0
    assert (python.parent.parent / setup_env.STAMP_NAME).exists()


def test_install_inputs_exist_in_the_repo():
    for name in setup_env.INPUTS:
        assert (REPO / name).is_file()


def test_nothing_needs_cortiview():
    """This version is shared without CortiView 2: no submodule, no package, no setup step."""
    assert not (REPO / ".gitmodules").exists()
    for name in ("requirements.txt", "requirements-dev.txt", "run.bat", "tools/setup_env.py",
                 "tools/make_package.py", "src/plugins/devices/devices.cfg"):
        text = (REPO / name).read_text(encoding="utf-8").lower()
        assert "cortiview" not in text and "viz3d" not in text and "mosquitto" not in text, name


def _bat(name):
    data = (REPO / name).read_bytes()
    assert data.count(b"\n") == data.count(b"\r\n"), f"{name} needs CRLF line endings"
    text = data.decode("ascii")
    # Every label that is jumped to exists
    labels = {line[1:].strip() for line in text.splitlines() if line.startswith(":")}
    for line in text.splitlines():
        if "goto :" in line:
            assert line.split("goto :", 1)[1].split()[0] in labels
    return text


def test_run_bat_runs_the_installer_and_the_gui():
    text = _bat("run.bat")
    assert (REPO / "tools" / "setup_env.py").is_file()
    assert (REPO / "run_gui.py").is_file()
    assert r'"%PY%" tools\setup_env.py --uv' in text
    assert r'"%PY%" run_gui.py' in text
    # Its own venv, never the development .venv; made again when the folder was copied or moved
    assert r'set "VENV=%CD%\.runtime\venv"' in text and ".venv" not in text.replace("(not .venv", "")
    assert r'if /i "%MADE_IN%"=="%CD%" goto :have_venv' in text
    assert '"%UV%" venv "%VENV%" --python 3.12' in text
    # The packages' paths add up to 170 characters: a deeper folder fails before downloading anything
    assert 'if not "%FOLDER:~90,1%"=="" goto :too_long' in text
    assert text.index("goto :too_long") < text.index("Downloading uv")


def test_run_bat_starts_the_viewer_when_asked():
    text = _bat("run.bat")
    assert (REPO / "run_viewer.py").is_file()
    # "--viewer [file]": the same setup, then the viewer; a dropped file's full path is taken
    # before the folder changes
    assert 'if /i not "%~1"=="--viewer" goto :app_chosen' in text
    assert 'if not "%~2"=="" set "OPEN=%~f2"' in text
    assert text.index('set "OPEN=%~f2"') < text.index('cd /d "%~dp0"')
    assert text.index("if defined VIEWER goto :start_viewer") > text.index(r'"%PY%" tools\setup_env.py')
    assert r'if defined OPEN "%PY%" run_viewer.py "%OPEN%"' in text
    assert r'if not defined OPEN "%PY%" run_viewer.py' in text
    assert r"logs\%APP_LOG%" in text and 'set "APP_LOG=signal_viewer.log"' in text


def test_run_viewer_bat_runs_run_bat_for_the_viewer():
    text = _bat("run_viewer.bat")
    assert 'call "%~dp0run.bat" --viewer %1' in text


def test_make_package_bat_runs_the_packer():
    text = _bat("make_package.bat")
    assert (REPO / "tools" / "make_package.py").is_file()
    assert r'".venv\Scripts\python.exe" tools\make_package.py --open' in text


def _runtime_python(root: Path) -> Path:
    base = root / ".runtime" / "python" / "cpython-3.12"
    base.mkdir(parents=True)
    return base


def _venv_with_qt(tmp_path: Path) -> Path:
    venv = tmp_path / "venv"
    qt_bin = venv.joinpath(*setup_env.QT_BIN)
    qt_bin.mkdir(parents=True)
    (qt_bin / setup_env.MSVCP).write_bytes(b"msvcp")
    return venv


def test_msvcp_is_put_next_to_run_bats_python(tmp_path):
    root = _make_root(tmp_path / "app")
    base = _runtime_python(root)
    venv = _venv_with_qt(tmp_path)
    assert setup_env.provide_msvcp(root, base, venv)
    assert (base / setup_env.MSVCP).read_bytes() == b"msvcp"
    assert not setup_env.provide_msvcp(root, base, venv)  # already there


def test_msvcp_is_never_put_next_to_another_python(tmp_path):
    root = _make_root(tmp_path / "app")
    other = tmp_path / "Python312"  # e.g. the development .venv's base
    other.mkdir()
    assert not setup_env.provide_msvcp(root, other, _venv_with_qt(tmp_path))
    assert not (other / setup_env.MSVCP).exists()
    base = _runtime_python(root)
    assert not setup_env.provide_msvcp(root, base, tmp_path / "no-qt-venv")  # nothing to copy


def test_msvcp_is_provided_also_when_the_packages_are_up_to_date(tmp_path, monkeypatch):
    root = _make_root(tmp_path / "app")
    base = _runtime_python(root)
    venv = _venv_with_qt(tmp_path)
    python = venv / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    (venv / setup_env.STAMP_NAME).write_text(setup_env.install_stamp(root), encoding="utf-8")
    monkeypatch.setattr(setup_env.subprocess, "run", lambda *a, **k: pytest.fail("installed"))
    argv = ["--uv", "uv.exe", "--root", str(root), "--python", str(python), "--base", str(base)]
    assert setup_env.main(argv) == 0
    assert (base / setup_env.MSVCP).exists()


def _site_packages(tmp_path: Path) -> Path:
    """zeroconf-like package (each .pyd with its .py), a package without sources, a DLL."""
    site = tmp_path / "venv" / "Lib" / "site-packages"
    for name in ("zeroconf/_dns", "zeroconf/_utils/time"):
        (site / name).parent.mkdir(parents=True, exist_ok=True)
        (site / f"{name}.cp312-win_amd64.pyd").write_bytes(b"MZ")
        (site / f"{name}.py").write_text("", encoding="utf-8")
    (site / "fast").mkdir()
    (site / "fast" / "core.cp312-win_amd64.pyd").write_bytes(b"MZ")
    (site / "pylsl" / "lib").mkdir(parents=True)
    (site / "pylsl" / "lib" / "lsl.dll").write_bytes(b"MZ")
    return site


def test_a_blocked_package_with_sources_switches_to_pure_python(tmp_path, capsys):
    site = _site_packages(tmp_path)
    blocked = {"zeroconf/_utils/time.cp312-win_amd64.pyd", "fast/core.cp312-win_amd64.pyd", "pylsl/lib/lsl.dll"}
    check = lambda path: path.relative_to(site).as_posix() in blocked  # noqa: E731
    setup_env.check_application_control(site.parent.parent, check)
    # all of zeroconf's compiled modules go: they use each other
    assert sorted(p.name for p in (site / "zeroconf").rglob("*.blocked")) == [
        "_dns.cp312-win_amd64.pyd.blocked", "time.cp312-win_amd64.pyd.blocked"]
    assert not list((site / "zeroconf").rglob("*.pyd"))
    assert (site / "fast" / "core.cp312-win_amd64.pyd").exists()  # no pure-Python version: kept
    assert "Windows blocks compiled parts of zeroconf: using its pure-Python version." in capsys.readouterr().out

    (site / "zeroconf" / "_dns.cp312-win_amd64.pyd").write_bytes(b"MZ")  # reinstalled by uv
    blocked.add("zeroconf/_dns.cp312-win_amd64.pyd")
    setup_env.check_application_control(site.parent.parent, check)
    assert not list((site / "zeroconf").rglob("*.pyd"))

    capsys.readouterr()
    setup_env.warn_blocked(site.parent.parent)
    out = capsys.readouterr().out
    assert "fast/core.cp312-win_amd64.pyd" in out and "pylsl/lib/lsl.dll" in out and "zeroconf" not in out
    assert "Smart App Control" in out


def test_nothing_blocked_nothing_changed(tmp_path, capsys):
    site = _site_packages(tmp_path)
    setup_env.check_application_control(site.parent.parent, lambda path: False)
    assert not list(site.rglob("*.blocked"))
    capsys.readouterr()
    setup_env.warn_blocked(site.parent.parent)
    assert capsys.readouterr().out == ""


def test_real_files_are_not_blocked_here():
    assert not setup_env.is_blocked(Path(sys.executable))
    assert not setup_env.is_blocked(REPO / "requirements.txt")  # not a DLL
    assert not setup_env.is_blocked(REPO / "no-such.dll")


def test_the_check_runs_after_an_install_and_its_warning_at_every_start(tmp_path, monkeypatch, capsys):
    root = _make_root(tmp_path / "app")
    python = _make_venv(tmp_path)
    venv = python.parent.parent
    checks = []
    monkeypatch.setattr(setup_env, "check_application_control", lambda v: checks.append(v))
    monkeypatch.setattr(setup_env.subprocess, "run", lambda command, cwd: SimpleNamespace(returncode=0))
    argv = ["--uv", "uv.exe", "--root", str(root), "--python", str(python)]
    assert setup_env.main(argv) == 0 and checks == [venv]
    (venv / setup_env.BLOCKED_NAME).write_text("fast/core.pyd\n", encoding="utf-8")
    capsys.readouterr()
    assert setup_env.main(argv) == 0 and checks == [venv]  # up to date: no new check
    assert "fast/core.pyd" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform != "win32", reason="Windows error modes")
def test_the_check_shows_no_bad_image_message_boxes(tmp_path):
    """Windows showed "python.exe - Bad Image" for each refused file on the test PC."""
    import ctypes

    get_mode = ctypes.WinDLL("kernel32").GetThreadErrorMode
    site = _site_packages(tmp_path)
    before = get_mode()
    modes = []
    setup_env.blocked_files(site, lambda path: modes.append(get_mode()) or False)
    assert modes and all(mode & setup_env.SEM_FAILCRITICALERRORS for mode in modes)
    assert get_mode() == before  # restored
