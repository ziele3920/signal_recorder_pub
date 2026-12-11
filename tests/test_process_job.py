"""ProcessJob: a worker and every process it starts end together (Windows Job Object)."""

import subprocess
import sys

import psutil
import pytest

from src.backend.process_job import ProcessJob
from tests.helpers import REPO_ROOT, wait_until

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Job Objects are Windows-only")

# The real interpreter: in a venv, Scripts\python.exe is a launcher that starts it
# as a child right away, before a job could be attached (multiprocessing starts
# the real interpreter for the same reason, so device workers are not affected).
PYTHON = getattr(sys, "_base_executable", sys.executable)
SLEEP = [PYTHON, "-c", "import time; time.sleep(120)"]

# A process that waits for a line on stdin, then starts a helper (grandchild)
# and prints the helper's pid, like a worker whose plugin starts OpenMuse.
PARENT = (
    "import subprocess, sys, time;"
    "sys.stdin.readline();"
    f"g = subprocess.Popen({SLEEP!r});"
    "print(g.pid, flush=True); time.sleep(120)"
)

# An app that puts a child in a job, lets it start a helper, prints both pids
# and dies without cleaning up (like a crash).
OWNER = (
    "import os, subprocess, sys; sys.path.insert(0, sys.argv[1]);"
    "from src.backend.process_job import ProcessJob;"
    "python = getattr(sys, '_base_executable', sys.executable);"
    f"child = subprocess.Popen([python, '-c', {PARENT!r}], stdin=subprocess.PIPE,"
    " stdout=subprocess.PIPE, text=True);"
    "job = ProcessJob.attach(child.pid);"
    "child.stdin.write('go\\n'); child.stdin.flush();"
    "helper = child.stdout.readline().strip();"
    "job.adopt_descendants(child.pid);"
    "print(child.pid, helper, flush=True);"
    "os._exit(0)"
)


def gone(*processes: psutil.Process) -> bool:
    def running(process):
        try:
            return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False

    return not any(running(p) for p in processes)


def start_tree(job_first=True):
    parent = subprocess.Popen([PYTHON, "-c", PARENT], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True)
    job = ProcessJob.attach(parent.pid, label="test parent") if job_first else None
    parent.stdin.write("go\n")
    parent.stdin.flush()
    helper = psutil.Process(int(parent.stdout.readline()))
    return job, psutil.Process(parent.pid), helper, parent


def test_killing_the_job_ends_the_process_and_what_it_started():
    job, parent, helper, popen = start_tree()
    try:
        assert job is not None and parent.is_running() and helper.is_running()
        job.kill()
        assert wait_until(lambda: gone(parent, helper), timeout=5)
        job.kill()  # idempotent
    finally:
        for process in (parent, helper):
            if process.is_running():
                process.kill()
        popen.wait()


def test_without_a_job_the_helper_outlives_its_parent():
    """What the job prevents: killing the parent alone leaves its helper running."""
    _, parent, helper, popen = start_tree(job_first=False)
    try:
        parent.kill()
        popen.wait()
        assert helper.is_running()
    finally:
        if helper.is_running():
            helper.kill()


def test_the_tree_ends_when_the_app_holding_the_job_dies():
    owner = subprocess.run([sys.executable, "-c", OWNER, str(REPO_ROOT)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=30)
    child_pid, helper_pid = (int(pid) for pid in owner.stdout.split())
    processes = []
    for pid in (child_pid, helper_pid):
        try:
            processes.append(psutil.Process(pid))
        except psutil.NoSuchProcess:
            pass  # already gone, as it should be
    assert wait_until(lambda: gone(*processes), timeout=5)


def test_helpers_that_break_away_are_adopted():
    """From a Microsoft Store Python, a venv's Scripts\\python.exe starts outside the job."""
    code = PARENT.replace(repr(SLEEP), repr([sys.executable, "-c", "import time; time.sleep(120)"]))
    popen = subprocess.Popen([PYTHON, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    job = ProcessJob.attach(popen.pid, label="test parent")
    popen.stdin.write("go\n")
    popen.stdin.flush()
    helper = psutil.Process(int(popen.stdout.readline()))
    wait_until(lambda: helper.children(), timeout=3)  # a venv launcher starts the interpreter
    tree = [psutil.Process(popen.pid), helper, *helper.children(recursive=True)]
    try:
        job.adopt_descendants(popen.pid)
        job.kill()
        assert wait_until(lambda: gone(*tree), timeout=5)
    finally:
        for process in tree:
            if not gone(process):
                process.kill()


def test_a_failed_attach_returns_none_and_warns(caplog):
    assert ProcessJob.attach(0, label="pid 0") is None  # pid 0 can't be opened
    assert "Could not tie pid 0 to a job" in caplog.text
