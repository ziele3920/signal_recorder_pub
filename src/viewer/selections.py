"""Which signals are ticked in each session, remembered between openings.

The first time a session opens, every signal of a stream is ticked unless the
stream is large (more than ``LARGE_STREAM`` channels, e.g. a C23's 121): then
only its first ``FIRST_OF_LARGE`` channels, so the window opens quickly and the
plots stay readable. Afterwards the session opens with what was ticked last
(signals that no longer exist are left out). Kept as JSON in the viewer's state
file, for the ``MAX_SESSIONS`` sessions changed last.
"""
from __future__ import annotations

import json

from src.recording_io import Session
from src.ui_common.ui_state import UiState

STATE_KEY = "selections"
LARGE_STREAM = 16
FIRST_OF_LARGE = 8
MAX_SESSIONS = 50


def default_selection(session: Session) -> list[str]:
    keys = []
    for stream in session.streams():
        channels = stream.signal_keys()
        keys += channels if len(channels) <= LARGE_STREAM else channels[:FIRST_OF_LARGE]
    return keys


def session_key(session: Session) -> str:
    """One session: its folder and id (whichever of its files was opened)."""
    return f"{session.folder.absolute()}|{session.id}"


class Selections:
    def __init__(self, ui_state: UiState):
        self._state = ui_state

    def _load(self) -> dict[str, list[str]]:
        try:
            stored = json.loads(self._state.text(STATE_KEY, "{}"))
        except ValueError:
            return {}
        return stored if isinstance(stored, dict) else {}

    def for_session(self, session: Session) -> list[str]:
        """The signals to tick when ``session`` opens."""
        remembered = self._load().get(session_key(session))
        if isinstance(remembered, list):
            known = set(session.signal_keys())
            kept = [key for key in remembered if key in known]
            if kept or not remembered:
                return kept  # an empty choice is a choice too
        return default_selection(session)

    def remember(self, session: Session, keys: list[str]) -> None:
        stored = self._load()
        stored.pop(session_key(session), None)
        stored[session_key(session)] = list(keys)  # last changed last
        for old in list(stored)[:-MAX_SESSIONS]:
            del stored[old]
        self._state.set_text(STATE_KEY, json.dumps(stored))
