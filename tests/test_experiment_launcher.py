"""ExperimentLauncher: a .bat experiment runs hidden, logs its output and ends with its processes."""

import logging
import re
import sys

import psutil
import pytest

from src.gui.services import experiment_launcher as el
from tests.helpers import wait_until

pytestmark = [
    pytest.mark.slow,
    pytest.mark.timeout(60),
    pytest.mark.skipif(sys.platform != "win32", reason="Windows .bat launchers"),
]

PYTHON = getattr(sys, "_base_executable", sys.executable)


def write_launcher(folder, body):
    """A start.bat like CortiDesigner's: run something, then pause."""
    path = folder / "start.bat"
    path.write_text("@echo off\r\n" + body + "\r\npause\r\n", encoding="utf-8")
    return path


def server_launcher(folder):
    """Runs a 'server' (a Python child process) until it is ended."""
    return write_launcher(folder, (
        f'"{PYTHON}" -c "import os, time; '
        "print('server pid', os.getpid(), 'in', os.getcwd(), flush=True); time.sleep(120)\""
    ))


def server_pid(caplog):
    match = re.search(r"server pid (\d+)", caplog.text)
    return int(match.group(1)) if match else None


def gone(pid):
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


@pytest.fixture
def log(caplog):
    caplog.set_level(logging.INFO, logger=el.__name__)
    return caplog


def test_only_existing_bat_or_cmd_files_are_launchers(tmp_path):
    assert el.launcher_problem(str(tmp_path / "start.sh")) == f"'{tmp_path / 'start.sh'}' is not a .bat or .cmd file"
    assert el.launcher_problem(str(tmp_path / "start.bat")) == f"'{tmp_path / 'start.bat'}' does not exist"
    assert el.launcher_problem(str(server_launcher(tmp_path))) is None
    with pytest.raises(ValueError, match="does not exist"):
        el.ExperimentLauncher().start(str(tmp_path / "other.bat"))


def test_it_runs_hidden_from_its_folder_and_ends_with_its_processes(tmp_path, log):
    folder = tmp_path / "my experiment"  # a space in the path
    folder.mkdir()
    launcher = el.ExperimentLauncher()
    launcher.start(str(server_launcher(folder)))
    try:
        assert wait_until(lambda: server_pid(log), timeout=15)  # its output is in the log
        assert f"in {folder}" in log.text  # started from its own folder
        assert launcher.running()
        pid = server_pid(log)
    finally:
        launcher.stop()
    assert gone(pid) and not launcher.running()
    assert "ended right after starting" not in log.text


def test_a_new_start_ends_the_previous_experiment(tmp_path, log):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    launcher = el.ExperimentLauncher()
    launcher.start(str(server_launcher(first)))
    try:
        assert wait_until(lambda: server_pid(log), timeout=15)
        first_pid = server_pid(log)
        launcher.start(str(server_launcher(second)))
        assert gone(first_pid)
        assert wait_until(lambda: f"in {second}" in log.text, timeout=15)
    finally:
        launcher.stop()


def test_a_launcher_that_ends_at_once_is_reported(tmp_path, log):
    launcher = el.ExperimentLauncher()
    launcher.start(str(write_launcher(tmp_path, "echo Python 3.9 or newer is required to run this experiment.")))
    assert wait_until(lambda: "ended right after starting" in log.text, timeout=15)
    (error,) = [r for r in log.records if r.levelno == logging.ERROR]  # the GUI shows errors
    assert "Python 3.9 or newer is required" in error.getMessage()
