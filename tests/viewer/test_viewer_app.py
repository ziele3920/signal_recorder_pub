"""The viewer: the start window (recent recordings, Open, drop, menu), opening a session into its
window and back, and what the user is told when a file can't be opened."""
from pathlib import Path

import pytest
from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt6.QtGui import QDragEnterEvent, QDropEvent
from PyQt6.QtTest import QTest

from src.ui_common.widgets import dialogs
from src.viewer import app as viewer_app
from src.viewer.session_window import SessionWindow, session_summary
from src.viewer.start_window import StartWindow
from tests.recordings import write_session


@pytest.fixture
def viewer(qtbot, tmp_path, monkeypatch):
    """A ViewerApp on its own state file; messages are recorded instead of shown."""
    told = []
    monkeypatch.setattr(dialogs, "inform", lambda parent, title, text, **kw: told.append((title, text)))
    monkeypatch.setattr(dialogs, "confirm", lambda parent, title, text, **kw: told.append((title, text)) or True)
    app = viewer_app.ViewerApp(tmp_path / "state.ini")
    qtbot.addWidget(app.start_window)
    app.told = told
    yield app
    if app.session_window is not None:
        app.session_window.closed.disconnect()
        app.session_window.close()


def test_opening_a_session_shows_its_window_and_lists_it(viewer, tmp_path, qtbot):
    path = write_session(tmp_path / "rec")
    viewer.show()
    assert viewer.start_window.isVisible() and viewer.start_window.recent_paths() == []
    assert viewer.start_window.empty_label.isVisible()

    assert viewer.open_path(str(path.parent / "recording_20261028_112724_Berry_PPG.csv"))
    window = viewer.session_window  # deleted by the app once closed: not qtbot's
    assert isinstance(window, SessionWindow) and window.isVisible() and not viewer.start_window.isVisible()
    assert window.windowTitle() == "Lab — Signal Viewer"
    assert window.signals.signal_count() == 3 and window.problems_banner.isHidden()
    assert viewer.start_window.recent_paths() == [str(path.parent / "recording_20261028_112724_Berry_PPG.csv")]
    assert viewer.start_window.start_folder == str(path.parent)

    window.close()  # back to the start
    assert viewer.session_window is None and viewer.start_window.isVisible()
    assert viewer.ui_state.window_geometry() is not None


def test_an_xdf_recording_opens_like_a_csv_one(viewer, tmp_path, qtbot, monkeypatch):
    from tests.test_recording_io_xdf import PREFIX, record
    import src.backend.recording_controller as rc

    class FixedDatetime(rc.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 16, 12, 0, 0)

    monkeypatch.setattr(rc, "datetime", FixedDatetime)
    record(tmp_path, "xdf")
    viewer.show()
    assert viewer.open_path(str(tmp_path / f"{PREFIX}.xdf"))
    window = viewer.session_window
    assert window.windowTitle() == "Lab — Signal Viewer" and window.signals.signal_count() == 6
    assert window.problems_banner.isHidden()
    qtbot.waitUntil(lambda: len(window.data) == 3, timeout=5000)  # every stream read in the background
    assert len(window.data["Berry:PPG"]) == 120


def test_an_hdf5_recording_opens_too(viewer, tmp_path, qtbot, monkeypatch):
    from tests.test_recording_io_xdf import PREFIX, record
    import src.backend.recording_controller as rc

    class FixedDatetime(rc.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 16, 12, 0, 0)

    monkeypatch.setattr(rc, "datetime", FixedDatetime)
    assert record(tmp_path, "hdf5").complete_output()
    viewer.show()
    assert viewer.open_path(str(tmp_path / f"{PREFIX}.h5"))
    window = viewer.session_window
    assert window.windowTitle() == "Lab — Signal Viewer" and window.signals.signal_count() == 6
    qtbot.waitUntil(lambda: len(window.data) == 3, timeout=5000)
    assert len(window.data["Muse_2:EEG"]) == 120


def test_a_snirf_file_of_another_program_opens(viewer, tmp_path, qtbot):
    from tests.test_snirf_reader import write_snirf
    path = write_snirf(tmp_path / "study.snirf", hb=True)
    viewer.show()
    assert viewer.open_path(str(path))
    window = viewer.session_window
    assert window.windowTitle() == "P01 — Signal Viewer" and window.signals.signal_count() == 8
    assert window.problems_banner.isHidden()
    qtbot.waitUntil(lambda: len(window.data) == 3, timeout=5000)  # Intensity, Hb, AUX
    assert len(window.data["c23 C231:Intensity"]) == 100
    assert viewer.start_window.recent_paths() == [str(path)]


def test_opening_another_session_replaces_the_open_one(viewer, tmp_path):
    first, second = write_session(tmp_path / "a"), write_session(tmp_path / "b", preset="Other")
    viewer.show()
    viewer.open_path(str(first))
    old = viewer.session_window
    viewer.open_path(str(second))
    assert viewer.session_window is not old and not old.isVisible()
    assert viewer.session_window.windowTitle().startswith("Other")
    assert len(viewer.start_window.recent_paths()) == 2


def test_a_file_that_is_not_a_recording_is_explained(viewer, tmp_path):
    other = tmp_path / "study.snirf"
    other.write_text("x")
    viewer.show()
    assert not viewer.open_path(str(other))
    assert viewer.told == [("Recording not opened", "study.snirf is not part of a recording this app can read "
                                                     "(Signal Recorder HDF5, SNIRF, XDF, Signal Recorder CSV).")]
    assert viewer.session_window is None and viewer.start_window.recent_paths() == []


def test_a_recent_recording_that_is_gone_can_be_removed(viewer, tmp_path):
    path = write_session(tmp_path / "rec")
    viewer.show()
    viewer.open_path(str(path))
    viewer.session_window.close()
    for file in path.parent.iterdir():
        file.unlink()
    viewer._refresh_recent()
    row = viewer.start_window.row(0)
    assert row.title_label.property("state") == "off"
    assert not viewer.open_path(str(path))
    assert viewer.told[0][0] == "Recording not found" and "does not exist" in viewer.told[0][1]
    assert viewer.start_window.recent_paths() == []  # the user chose Remove from list


def test_a_session_given_at_start_opens_at_once(viewer, tmp_path):
    path = write_session(tmp_path / "rec")
    viewer.show(str(path))
    assert viewer.session_window is not None and not viewer.start_window.isVisible()


def test_problems_are_shown_over_the_session(viewer, tmp_path):
    path = write_session(tmp_path / "rec", manifest=False)
    viewer.show()
    viewer.open_path(str(path))
    window = viewer.session_window
    assert window.isVisible() and not window.problems_banner.isHidden()
    assert "no session file" in window.problems_label.text()
    assert session_summary(window.reader).endswith("2 devices · Signal Recorder CSV (no session file)")


def test_the_session_summary(viewer, tmp_path):
    viewer.open_path(str(write_session(tmp_path / "rec", seconds=95.0)))
    summary = session_summary(viewer.session_window.reader)
    assert " · 1 min 35 s · 2 devices · Signal Recorder CSV (session v1)" in summary
    assert summary.split(" · ")[0].endswith(" 2026, " + summary.split(" · ")[0].split(", ")[1])  # day, time


# ── the start window on its own ───────────────────────────────────────────


@pytest.fixture
def start(qtbot):
    window = StartWindow()
    qtbot.addWidget(window)
    window.show()
    window.opened, window.removed = [], []
    window.open_requested.connect(window.opened.append)
    window.remove_requested.connect(window.removed.append)
    return window


def entries_for(tmp_path, count=2):
    from src.recording_io import open_session
    from src.viewer.recent_sessions import RecentSession
    paths = [write_session(tmp_path / f"s{i}", preset=f"P{i}") for i in range(count)]
    return [RecentSession.from_session(p, open_session(p).session) for p in paths]


def test_recent_rows_show_when_preset_length_devices_and_folder(start, tmp_path):
    entries = entries_for(tmp_path)
    start.set_recent(entries)
    row = start.row(0)
    texts = [label.text() for label in row.findChildren(type(row.title_label))]
    assert "P0" in texts and "1 min 0 s" in texts and "C23" in texts and "Berry" in texts
    assert row.folder_label.text() == str(entries[0].folder)
    assert start.recent_list.currentRow() == 0 and start.empty_label.isHidden()


def test_enter_double_click_delete_and_the_menu(start, tmp_path, qtbot):
    entries = entries_for(tmp_path)
    start.set_recent(entries)
    start.recent_list.setFocus()
    QTest.keyClick(start.recent_list, Qt.Key.Key_Return)
    assert start.opened == [entries[0].path]
    start.recent_list.setCurrentRow(1)
    QTest.keyClick(start.recent_list, Qt.Key.Key_Delete)
    assert start.removed == [entries[1].path]
    menu = start.entry_menu(entries[1].path)
    actions = {action.text(): action for action in menu.actions() if action.text()}
    assert list(actions) == ["Open", "Open folder", "Remove from list"] and actions["Open folder"].isEnabled()
    actions["Open"].trigger()
    assert start.opened[-1] == entries[1].path


def test_open_recording_asks_for_a_file(start, monkeypatch, tmp_path):
    asked = []

    def pick(parent, title, folder, filters):
        asked.append((title, folder, filters))
        return str(tmp_path / "x.csv"), ""

    monkeypatch.setattr("src.viewer.start_window.QFileDialog.getOpenFileName", pick)
    start.start_folder = str(tmp_path)
    start.open_button.click()
    assert asked == [("Open recording", str(tmp_path), "Recordings (recording_* *.xdf *.h5 *.snirf);;All files (*)")]
    assert start.opened == [str(tmp_path / "x.csv")]
    monkeypatch.setattr("src.viewer.start_window.QFileDialog.getOpenFileName", lambda *a: ("", ""))
    start.browse()  # cancelled: nothing
    assert len(start.opened) == 1


def test_a_dropped_file_is_opened(start, tmp_path):
    data = QMimeData()
    data.setUrls([QUrl.fromLocalFile(str(tmp_path / "recording_x.csv"))])
    enter = QDragEnterEvent(QPoint(10, 10), Qt.DropAction.CopyAction, data, Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier)
    start.dragEnterEvent(enter)
    assert enter.isAccepted() and start.drop_zone.property("state") == "active"
    drop = QDropEvent(QPointF(10, 10), Qt.DropAction.CopyAction, data, Qt.MouseButton.LeftButton,
                      Qt.KeyboardModifier.NoModifier)
    start.dropEvent(drop)
    assert start.opened == [str(Path(tmp_path / "recording_x.csv"))] and start.drop_zone.property("state") == ""
    text_only = QMimeData()
    text_only.setText("hello")
    ignored = QDragEnterEvent(QPoint(10, 10), Qt.DropAction.CopyAction, text_only, Qt.MouseButton.LeftButton,
                              Qt.KeyboardModifier.NoModifier)
    ignored.ignore()
    start.dragEnterEvent(ignored)
    assert not ignored.isAccepted()


def test_the_viewer_has_its_own_icon_and_taskbar_id():
    assert viewer_app.APP_ICON.is_file() and viewer_app.WINDOWS_APP_ID == "SignalViewer.App"
    assert viewer_app.STATE_FILE.name == "viewer_state.local.ini"
