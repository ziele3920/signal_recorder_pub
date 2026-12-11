"""Qt bridge from the logging system to GUI popups, plus a slot guard.

Records at ERROR/CRITICAL are surfaced to the user as a popup; everything below
goes only to the log (handled by the root logger's file/console handlers).

A ``GuiLogHandler`` attached to the root logger emits a Qt signal for each
qualifying record. Emitting a signal is thread-safe in Qt (it is queued onto the
GUI thread), so this works from the backend daemon threads exactly like
``OrchestratorBridge``. Identical messages are coalesced within a short window so
a reconnection storm produces one dialog, not many.
"""

import functools
import logging
import time

from PyQt6.QtCore import QObject, pyqtSignal

logger = logging.getLogger(__name__)

# Suppress repeats of the same popup text within this window (seconds).
_DEDUPE_WINDOW_S = 5.0


class LogSignalEmitter(QObject):
    """Carries log records from any thread onto the GUI thread via a signal."""

    record = pyqtSignal(str, str)  # (levelname, message)


class GuiLogHandler(logging.Handler):
    """Logging handler that forwards ERROR+ records to a Qt signal as popups."""

    def __init__(self, level: int = logging.ERROR):
        super().__init__(level=level)
        self.emitter = LogSignalEmitter()
        self._recent: dict[str, float] = {}

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
            now = time.monotonic()
            last = self._recent.get(message)
            if last is not None and (now - last) < _DEDUPE_WINDOW_S:
                return
            self._recent[message] = now
            # Trim the dedupe cache opportunistically.
            if len(self._recent) > 64:
                cutoff = now - _DEDUPE_WINDOW_S
                self._recent = {m: t for m, t in self._recent.items() if t >= cutoff}
            self.emitter.record.emit(record.levelname, message)
        except Exception:  # never let logging crash the app
            self.handleError(record)


def gui_safe(func):
    """Decorator for GUI slots fed by backend signals.

    Logs any exception instead of letting it escape into Qt, which in PyQt6
    would abort the whole process. The error is logged at ERROR level, so it
    also reaches the user via ``GuiLogHandler``.
    """

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except Exception:
            logger.exception("Unhandled exception in GUI slot %s", func.__name__)
            return None

    return wrapper
