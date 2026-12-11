"""Reads a session's signal streams in the background, one after another.

``start(stream_ids)`` reads them in that order on a worker thread through the
session's reader; the signals arrive on the Qt thread (the loader lives
there): ``progress(stream_id, fraction)``, ``loaded(stream_id, StreamData)``,
``failed(stream_id, message)`` and ``finished()`` once all are done. ``stop()``
asks the thread to stop after the chunk it is reading and waits for it, so the
reader can be closed safely after.
"""
from __future__ import annotations

import logging
import threading

from PyQt6.QtCore import QObject, pyqtSignal

from src.recording_io import RecordingError, SessionReader, StreamData

logger = logging.getLogger(__name__)

# How long ``stop()`` waits for the thread (it stops after the chunk it is reading).
STOP_TIMEOUT_S = 5.0


class _Stopped(Exception):
    pass


class StreamLoader(QObject):
    progress = pyqtSignal(str, float)
    loaded = pyqtSignal(str, object)
    failed = pyqtSignal(str, str)
    finished = pyqtSignal()

    def __init__(self, reader: SessionReader, parent=None):
        super().__init__(parent)
        self.reader = reader
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, stream_ids: list[str]) -> None:
        if self._thread is not None:
            raise RuntimeError("The loader runs once")
        self._thread = threading.Thread(target=self._run, args=(list(stream_ids),), name="StreamLoader", daemon=True)
        self._thread.start()

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(STOP_TIMEOUT_S)
            if self._thread.is_alive():
                logger.warning("The stream loader did not stop within %.0f s", STOP_TIMEOUT_S)

    def _run(self, stream_ids: list[str]) -> None:
        for stream_id in stream_ids:
            if self._stop.is_set():
                return

            def report(fraction: float, stream_id=stream_id) -> None:
                if self._stop.is_set():
                    raise _Stopped()
                self.progress.emit(stream_id, float(fraction))

            try:
                report(0.0)
                data: StreamData = self.reader.read(stream_id, progress=report)
            except _Stopped:
                return
            except RecordingError as error:
                self.failed.emit(stream_id, str(error))
                continue
            except Exception as error:  # a reader's bug must not kill the thread silently
                logger.exception("Reading %s failed", stream_id)
                self.failed.emit(stream_id, f"{stream_id} could not be read: {error}")
                continue
            if self._stop.is_set():
                return
            self.loaded.emit(stream_id, data)
        if not self._stop.is_set():
            self.finished.emit()
