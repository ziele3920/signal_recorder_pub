"""The recordings opened lately, newest first, for the start window.

Each entry keeps what the list shows (when, preset, length, devices, folder),
taken from the session when it was opened, so the list appears at once without
reading any recording (folders may be on a slow network drive). Kept as JSON in
the viewer's state file (``UiState``); a session is one entry, whichever of its
files was opened.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import logging
from pathlib import Path

from src.recording_io import Session
from src.ui_common.ui_state import UiState

logger = logging.getLogger(__name__)

MAX_RECENT = 15
STATE_KEY = "recent_sessions"


@dataclass(frozen=True)
class RecentSession:
    path: str  # the file that was opened
    id: str  # e.g. recording_20261028_112724
    title: str = ""  # the recorder's preset
    started_at: str = ""  # ISO time
    duration_s: float | None = None
    devices: list[str] = field(default_factory=list)
    format: str = ""

    @classmethod
    def from_session(cls, path: str | Path, session: Session) -> "RecentSession":
        duration = session.end_time - session.start_time if session.end_time is not None else None
        if duration is None and isinstance(session.extra.get("duration_s"), (int, float)):
            duration = float(session.extra["duration_s"])
        return cls(path=str(Path(path).absolute()), id=session.id, title=session.title,
                   started_at=session.started_at.isoformat() if session.started_at else "",
                   duration_s=duration, devices=[device.name for device in session.devices], format=session.format)

    @property
    def folder(self) -> Path:
        return Path(self.path).parent

    @property
    def started(self) -> datetime | None:
        try:
            return datetime.fromisoformat(self.started_at) if self.started_at else None
        except ValueError:
            return None

    def exists(self) -> bool:
        try:
            return Path(self.path).is_file()
        except OSError:
            return False

    def same_session(self, other: "RecentSession") -> bool:
        return self.id == other.id and self.folder == other.folder


class RecentSessions:
    def __init__(self, ui_state: UiState, limit: int = MAX_RECENT):
        self._state = ui_state
        self.limit = limit

    def entries(self) -> list[RecentSession]:
        try:
            rows = json.loads(self._state.text(STATE_KEY, "[]"))
        except ValueError:
            logger.warning("The list of recent recordings can't be read; it starts empty")
            return []
        entries = []
        for row in rows if isinstance(rows, list) else []:
            try:
                entries.append(RecentSession(**row))
            except TypeError:
                continue  # an entry of another shape: dropped
        return entries

    def add(self, path: str | Path, session: Session) -> RecentSession:
        """Put a session at the top (replacing its earlier entry); the oldest beyond the limit go."""
        entry = RecentSession.from_session(path, session)
        entries = [entry] + [e for e in self.entries() if not e.same_session(entry)]
        self._save(entries[:self.limit])
        return entry

    def remove(self, path: str | Path) -> None:
        self._save([e for e in self.entries() if Path(e.path) != Path(path)])

    def _save(self, entries: list[RecentSession]) -> None:
        self._state.set_text(STATE_KEY, json.dumps([asdict(e) for e in entries]))
