"""What every recording reader does, whatever its format.

A reader class says whether a file belongs to a session it can read
(``probe``, quick: a name or a file header), opens that session (its devices,
streams, channels and events, without the samples) and reads one stream's
samples, all of them or a time window (``read``). The viewer only talks to this
interface, so a new output format of the recorder needs a new reader class and
a line in ``registry.READERS``, nothing else.

``read`` may be called from a worker thread (one at a time per stream); it
reports how far it got with ``progress(fraction)``.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable

from src.recording_io.model import Session, StreamData

Progress = Callable[[float], None]


class RecordingError(Exception):
    """A session or stream that can't be read; the message is for the user."""


class SessionReader(ABC):
    """Reads one session of one format; made with the path of any of the session's files."""

    #: The format, for people (e.g. "Signal Recorder CSV").
    FORMAT = ""

    @classmethod
    @abstractmethod
    def probe(cls, path: Path) -> bool:
        """True if ``path`` is a file of a session this reader can open (quick; never raises)."""

    def __init__(self, path: Path):
        self.path = Path(path)

    @property
    @abstractmethod
    def session(self) -> Session:
        """The session (read when the reader was made)."""

    @abstractmethod
    def read(self, stream_id: str, start: float | None = None, end: float | None = None,
             progress: Progress | None = None) -> StreamData:
        """The samples of a signal stream (``device:stream``) from ``start`` to ``end`` (session
        clock, inclusive; None: from the first / to the last). Raises ``RecordingError``."""

    def close(self) -> None:
        """Let go of files and memory (the reader is not used after)."""
