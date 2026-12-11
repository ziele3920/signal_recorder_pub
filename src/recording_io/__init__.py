"""Reading recordings, whatever format they were saved in.

``open_session(path)`` gives the reader of the session a file belongs to;
``reader.session`` describes it (``model.py``) and ``reader.read(stream_id,
start, end)`` gives samples. A new format is a new ``base.SessionReader`` in
``registry.READERS``. Plain Python and numpy/pandas: no Qt, no recorder code.
"""
from src.recording_io.base import RecordingError, SessionReader
from src.recording_io.model import (
    MARKER, MARKERS, NOTE, PAUSE, SIGNALS, SLOW, STALL, SYSTEM, Channel, Device, Event, Session, Span, Stream,
    StreamData,
)
from src.recording_io.registry import READERS, open_session, reader_class_for

__all__ = [
    "MARKER", "MARKERS", "NOTE", "PAUSE", "SIGNALS", "SLOW", "STALL", "SYSTEM", "Channel", "Device", "Event",
    "READERS", "RecordingError", "Session", "SessionReader", "Span", "Stream", "StreamData", "open_session",
    "reader_class_for",
]
