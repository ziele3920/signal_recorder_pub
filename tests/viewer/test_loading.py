"""Reading a session's streams in the background, the progress strip, failures in the banner, and
the ticked signals remembered per session."""
import time

import numpy as np
import pytest

from src.recording_io import RecordingError, open_session
from src.ui_common.ui_state import UiState
from src.viewer.loader import StreamLoader
from src.viewer.selections import FIRST_OF_LARGE, Selections, default_selection, session_key
from src.viewer.session_window import SessionWindow
from tests.recordings import START, write_session

BIG = {("C23", "DATA"): (10.0, [f"ch{i}" for i in range(20)]), ("Berry", "PPG"): (50.0, ["pleth", "ir"])}


def test_the_loader_reads_every_stream_in_order(qtbot, tmp_path):
    reader = open_session(write_session(tmp_path))
    loader = StreamLoader(reader)
    seen = []
    loader.progress.connect(lambda stream, fraction: seen.append(("progress", stream, fraction)))
    loader.loaded.connect(lambda stream, data: seen.append(("loaded", stream, len(data))))
    with qtbot.waitSignal(loader.finished, timeout=10_000):
        loader.start(["Berry:PPG", "C23:DATA"])
    assert [s for s in seen if s[0] == "loaded"] == [("loaded", "Berry:PPG", 3000), ("loaded", "C23:DATA", 600)]
    assert seen[0] == ("progress", "Berry:PPG", 0.0) and ("progress", "C23:DATA", 1.0) in seen
    assert not loader.is_running()
    with pytest.raises(RuntimeError):
        loader.start([])  # once


def test_a_stream_that_fails_does_not_stop_the_others(qtbot, tmp_path):
    reader = open_session(write_session(tmp_path))
    loader = StreamLoader(reader)
    failed, loaded = [], []
    loader.failed.connect(lambda stream, message: failed.append((stream, message)))
    loader.loaded.connect(lambda stream, data: loaded.append(stream))
    (tmp_path / "recording_20261028_112724_C23_DATA.csv").unlink()
    with qtbot.waitSignal(loader.finished, timeout=10_000):
        loader.start(["C23:DATA", "Nobody:X", "Berry:PPG"])
    assert [stream for stream, _ in failed] == ["C23:DATA", "Nobody:X"] and loaded == ["Berry:PPG"]
    assert "can't be read" in failed[0][1]


def test_a_reader_bug_is_reported_too(qtbot, tmp_path, monkeypatch):
    reader = open_session(write_session(tmp_path))
    monkeypatch.setattr(reader, "read", lambda *a, **k: 1 / 0)
    loader = StreamLoader(reader)
    failed = []
    loader.failed.connect(lambda stream, message: failed.append(message))
    with qtbot.waitSignal(loader.finished, timeout=10_000):
        loader.start(["Berry:PPG"])
    assert failed == ["Berry:PPG could not be read: division by zero"]


def test_stop_ends_the_reading_after_its_chunk(qtbot, tmp_path, monkeypatch):
    reader = open_session(write_session(tmp_path))
    chunks = []

    def slow_read(stream_id, start=None, end=None, progress=None):
        for step in range(100):
            chunks.append(step)
            progress(step / 100)
            time.sleep(0.01)
        raise AssertionError("not stopped")

    monkeypatch.setattr(reader, "read", slow_read)
    loader = StreamLoader(reader)
    finished = []
    loader.finished.connect(lambda: finished.append(True))
    loader.start(["Berry:PPG", "C23:DATA"])
    qtbot.waitUntil(lambda: len(chunks) > 3)
    loader.stop()
    assert not loader.is_running() and len(chunks) < 100
    qtbot.wait(50)
    assert finished == []


# ── selections ────────────────────────────────────────────────────────────


def test_the_first_time_large_streams_show_their_first_channels(tmp_path):
    session = open_session(write_session(tmp_path, streams=BIG)).session
    assert default_selection(session) == [f"C23:DATA:ch{i}" for i in range(FIRST_OF_LARGE)] + [
        "Berry:PPG:pleth", "Berry:PPG:ir"]


def test_the_ticked_signals_are_remembered_per_session(tmp_path):
    state = UiState(tmp_path / "state.ini")
    first = open_session(write_session(tmp_path / "a", streams=BIG)).session
    second = open_session(write_session(tmp_path / "b", streams=BIG)).session
    selections = Selections(state)
    selections.remember(first, ["Berry:PPG:ir", "C23:DATA:ch19", "Gone:X:y"])
    again = Selections(UiState(tmp_path / "state.ini"))
    assert again.for_session(first) == ["Berry:PPG:ir", "C23:DATA:ch19"]  # what no longer exists left out
    assert again.for_session(second) == default_selection(second)  # another session: its own
    selections.remember(first, [])
    assert selections.for_session(first) == []  # nothing ticked is remembered too
    selections.remember(first, ["Gone:X:y"])
    assert selections.for_session(first) == default_selection(first)  # nothing of it left: the first view
    assert session_key(first).endswith("|recording_20261028_112724") and session_key(first) != session_key(second)


def test_only_the_last_sessions_are_remembered(tmp_path, monkeypatch):
    monkeypatch.setattr("src.viewer.selections.MAX_SESSIONS", 2)
    selections = Selections(UiState(tmp_path / "state.ini"))
    sessions = [open_session(write_session(tmp_path / f"s{i}")).session for i in range(3)]
    for session in sessions:
        selections.remember(session, ["Berry:PPG:pleth"])
    assert selections.for_session(sessions[0]) == default_selection(sessions[0])
    assert selections.for_session(sessions[2]) == ["Berry:PPG:pleth"]


def test_a_damaged_selection_store_is_ignored(tmp_path):
    state = UiState(tmp_path / "state.ini")
    state.set_text("selections", "[1, 2")
    session = open_session(write_session(tmp_path)).session
    assert Selections(state).for_session(session) == default_selection(session)
    Selections(state).remember(session, ["Berry:PPG:pleth"])
    assert Selections(state).for_session(session) == ["Berry:PPG:pleth"]


# ── the session window ────────────────────────────────────────────────────


@pytest.fixture
def window_for(qtbot, tmp_path):
    windows = []

    def make(path, selections=None):
        window = SessionWindow(open_session(path), selections)
        qtbot.addWidget(window)
        window.show()
        windows.append(window)
        return window

    yield make
    for window in windows:
        window.loader.stop()


def test_the_window_reads_every_stream_ticked_ones_first(window_for, tmp_path, qtbot):
    selections = Selections(UiState(tmp_path / "state.ini"))
    path = write_session(tmp_path / "rec", streams=BIG)
    selections.remember(open_session(path).session, ["Berry:PPG:pleth"])
    window = window_for(path, selections)
    assert window._to_load == ["Berry:PPG", "C23:DATA"]  # the ticked stream first
    assert window.signals.checked_keys() == ["Berry:PPG:pleth"]
    loaded = []
    window.stream_loaded.connect(loaded.append)
    assert window.is_loading()
    qtbot.waitUntil(lambda: not window.is_loading(), timeout=10_000)
    assert len(window.data) == 2 and window.loading_strip.isHidden()
    assert loaded == ["Berry:PPG", "C23:DATA"]
    assert len(window.data["C23:DATA"]) == 600 and window.data["C23:DATA"].times[0] == START
    assert np.isfinite(window.data["Berry:PPG"].values).all()


def test_the_strip_shows_which_stream_is_read(window_for, tmp_path, monkeypatch):
    monkeypatch.setattr(StreamLoader, "start", lambda self, ids: None)  # nothing read: the strip stays
    window = window_for(write_session(tmp_path))
    assert window.loading_strip.isVisibleTo(window)
    window._on_progress("Berry:PPG", 0.5)
    assert window.loading_label.text() == "Reading Berry › PPG (2 of 2)"
    assert window.loading_bar.value() == 750


def test_changes_to_the_ticked_signals_are_remembered(window_for, tmp_path, qtbot):
    selections = Selections(UiState(tmp_path / "state.ini"))
    path = write_session(tmp_path / "rec")
    window = window_for(path, selections)
    window.signals.clear_all_button.click()
    assert selections.for_session(open_session(path).session) == []


def test_a_stream_that_cannot_be_read_is_listed_with_the_problems(window_for, tmp_path, qtbot):
    path = write_session(tmp_path / "rec")
    reader = open_session(path)
    bad = path.parent / "recording_20261028_112724_C23_DATA.csv"
    bad.write_text("timestamp,S1-D1 760,S1-D1 850\n1.0,x,y\n", encoding="utf-8")  # text, not numbers
    window = SessionWindow(reader)
    qtbot.addWidget(window)
    window.show()
    qtbot.waitUntil(lambda: window.loading_strip.isHidden(), timeout=10_000)
    assert list(window.data) == ["Berry:PPG"] and not window.problems_banner.isHidden()
    assert "recording_20261028_112724_C23_DATA.csv can&#x27;t be read" in window.problems_label.text()


def test_a_session_without_signal_streams(window_for, tmp_path):
    window = window_for(write_session(tmp_path, streams={}))
    assert window.loading_strip.isHidden() and window._to_load == []


def test_closing_stops_the_reading_first(window_for, tmp_path):
    window = window_for(write_session(tmp_path))
    stopped = []
    original = window.loader.stop
    window.loader.stop = lambda: (stopped.append(True), original())
    closed = []
    window.closed.connect(lambda: closed.append(bool(stopped)))
    window.close()
    assert closed == [True]


def test_reading_errors_are_recording_errors(tmp_path):
    reader = open_session(write_session(tmp_path))
    with pytest.raises(RecordingError):
        reader.read("C23:NOPE")
