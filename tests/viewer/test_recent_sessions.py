"""The recordings opened lately: newest first, one entry per session, kept in the state file."""
from src.recording_io import open_session
from src.ui_common.ui_state import UiState
from src.viewer.recent_sessions import RecentSession, RecentSessions
from tests.recordings import write_session


def test_entries_keep_what_the_list_shows(tmp_path):
    path = write_session(tmp_path / "a", preset="cas-thin-band", seconds=60.0)
    recent = RecentSessions(UiState(tmp_path / "state.ini"))
    entry = recent.add(path, open_session(path).session)
    assert entry == RecentSession(path=str(path.absolute()), id="recording_20261028_112724", title="cas-thin-band",
                                  started_at="2026-10-28T11:27:24+00:00", duration_s=60.0, devices=["C23", "Berry"],
                                  format="Signal Recorder CSV (session v1)")
    assert entry.started.hour == 11 and entry.folder == path.parent and entry.exists()
    again = RecentSessions(UiState(tmp_path / "state.ini"))  # kept in the file
    assert again.entries() == [entry]


def test_newest_first_one_entry_per_session_and_a_limit(tmp_path):
    state = UiState(tmp_path / "state.ini")
    recent = RecentSessions(state, limit=3)
    paths = [write_session(tmp_path / f"s{i}") for i in range(4)]
    for path in paths:
        recent.add(path, open_session(path).session)
    assert [e.path for e in recent.entries()] == [str(p) for p in (paths[3], paths[2], paths[1])]
    other_file = paths[1].parent / "recording_20261028_112724_C23_DATA.csv"  # the same session again
    recent.add(other_file, open_session(other_file).session)
    assert [e.path for e in recent.entries()] == [str(other_file), str(paths[3]), str(paths[2])]
    recent.remove(paths[3])
    assert [e.path for e in recent.entries()] == [str(other_file), str(paths[2])]


def test_a_session_without_its_end_or_time_of_day(tmp_path):
    path = write_session(tmp_path, manifest=False)
    entry = RecentSessions(UiState(tmp_path / "state.ini")).add(path, open_session(path).session)
    assert entry.duration_s is None and entry.title == "" and entry.started.minute == 27  # from the file name


def test_a_damaged_list_starts_empty(tmp_path):
    state = UiState(tmp_path / "state.ini")
    state.set_text("recent_sessions", "{not json")
    assert RecentSessions(state).entries() == []
    state.set_text("recent_sessions", '[{"path": "x", "id": "y"}, {"unknown": 1}, 3]')
    assert [e.path for e in RecentSessions(state).entries()] == ["x"]
    assert not RecentSessions(state).entries()[0].exists()
