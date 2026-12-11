"""Runs a session's experiment (e.g. a CortiDesigner package's ``start.bat``).

The launcher runs without a window, from its own folder, as a double-click
would; whatever it prints goes to the log. If it ends right after starting
(e.g. Python is missing), that is logged as an error, which the GUI shows. It
keeps running after the recording stops (e.g. to download results in the
browser) and is ended, with every process it started, when the next experiment
starts or the app closes.
"""

import contextlib
import logging
import os
import subprocess
import threading
import time
from pathlib import Path

import psutil

logger = logging.getLogger(__name__)

LAUNCHER_SUFFIXES = (".bat", ".cmd")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# A launcher that ends this soon did not start its experiment.
QUICK_EXIT_S = 10.0


def launcher_problem(path: str) -> str | None:
    """Why ``path`` can't be started as an experiment, or None if it can."""
    file = Path(path)
    if file.suffix.lower() not in LAUNCHER_SUFFIXES:
        return f"'{path}' is not a .bat or .cmd file"
    if not file.is_file():
        return f"'{path}' does not exist"
    return None


class ExperimentLauncher:
    """Starts one experiment launcher at a time and ends it with all its processes."""

    def __init__(self):
        self._process: subprocess.Popen | None = None
        self.path: str | None = None

    def start(self, path: str) -> None:
        """End the previous experiment, then start ``path``.

        Raises:
            ValueError: If ``path`` is not an existing .bat/.cmd file.
            OSError: If it could not be started.
        """
        problem = launcher_problem(path)
        if problem:
            raise ValueError(problem)
        self.stop()
        file = Path(path).resolve()
        # Python launchers print UTF-8 at once, so the log gets their lines as they come.
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
        process = subprocess.Popen(
            ["cmd.exe", "/d", "/c", str(file)],
            cwd=str(file.parent),
            stdin=subprocess.DEVNULL,  # a closing "pause" returns at once
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=NO_WINDOW,
            env=env,
        )
        self._process, self.path = process, str(file)
        threading.Thread(
            target=self._log_output,
            args=(process, file.parent.name, time.monotonic()),
            daemon=True,
            name="Experiment",
        ).start()
        logger.info("Experiment started: %s", file)

    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def stop(self) -> None:
        """End the experiment launcher and everything it started (e.g. its local server)."""
        process, self._process = self._process, None
        if process is None or process.poll() is not None:
            return
        try:
            root = psutil.Process(process.pid)
            tree = root.children(recursive=True) + [root]
        except psutil.Error:
            tree = []
        for member in tree:
            with contextlib.suppress(psutil.Error):
                member.kill()
        psutil.wait_procs(tree, timeout=3)
        logger.info("Experiment ended: %s", self.path)

    def _log_output(self, process: subprocess.Popen, label: str, started: float) -> None:
        lines: list[str] = []
        for raw in process.stdout:
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                logger.info("[experiment %s] %s", label, line)
                lines.append(line)
        code = process.wait()
        if process is not self._process:
            return  # ended by stop()
        if time.monotonic() - started < QUICK_EXIT_S:
            logger.error(
                "The experiment '%s' ended right after starting (exit code %s): %s",
                label, code, " / ".join(lines[-3:]) or "no output",
            )
        else:
            logger.info("Experiment '%s' ended by itself (exit code %s)", label, code)
