"""Which reader opens a file: the first in ``READERS`` whose ``probe`` accepts it."""
from __future__ import annotations

from pathlib import Path

from src.recording_io.base import RecordingError, SessionReader
from src.recording_io.signal_recorder_csv import SignalRecorderCsvReader
from src.recording_io.signal_recorder_hdf5 import SignalRecorderHdf5Reader
from src.recording_io.signal_recorder_xdf import SignalRecorderXdfReader
from src.recording_io.snirf import SnirfReader

# Newest formats first.
# The recorder's HDF5 first: it also opens its own files renamed to .snirf (with their SNIRF group).
READERS: list[type[SessionReader]] = [
    SignalRecorderHdf5Reader, SnirfReader, SignalRecorderXdfReader, SignalRecorderCsvReader,
]


def reader_class_for(path: str | Path) -> type[SessionReader] | None:
    path = Path(path)
    return next((reader for reader in READERS if reader.probe(path)), None)


def open_session(path: str | Path) -> SessionReader:
    """The reader of the session ``path`` (any of its files) belongs to. Raises ``RecordingError``."""
    path = Path(path)
    if not path.is_file():
        raise RecordingError(f"{path} does not exist or is not a file.")
    reader = reader_class_for(path)
    if reader is None:
        formats = ", ".join(r.FORMAT for r in READERS)
        raise RecordingError(f"{path.name} is not part of a recording this app can read ({formats}).")
    return reader(path)
