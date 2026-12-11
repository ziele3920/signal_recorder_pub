"""The recording screen around the plots: signals tree, marker tiles and keys, notes, recent
markers, banners, the collapsible side panel and the plot settings."""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from src.gui.models.presets import MarkerConfig
from src.gui.views.recording_view import RecordingView
from src.ui_common import theme

KEYS = ["C23:DATA:S1-D1 760", "C23:DATA:S1-D1 850", "Berry:PPG:pleth", "Berry:PPG:ir_adc", "Berry:VITALS:spo2"]


@pytest.fixture
def view(qtbot):
    widget = RecordingView()
    qtbot.addWidget(widget)
    widget.resize(1200, 800)
    widget.show()
    widget.selected = []
    widget.plot_panel.set_selected_signals = lambda keys: widget.selected.append(sorted(keys))
    widget.events = []
    widget.marker_clicked.connect(lambda n: widget.events.append(("marker", n)))
    widget.note_started.connect(lambda: widget.events.append(("note started",)))
    widget.note_submitted.connect(lambda text: widget.events.append(("note", text)))
    widget.note_cancelled.connect(lambda: widget.events.append(("note cancelled",)))
    widget.resume_requested.connect(lambda: widget.events.append(("resume",)))
    widget.side_panel_toggled.connect(lambda shown: widget.events.append(("side panel", shown)))
    return widget


def test_the_signals_tree_drives_the_plots(view, qtbot):
    """The tree itself is tested in tests/ui_common/test_signal_tree.py."""
    shown = []
    view.plot_panel.configure_signals = lambda keys: shown.append(("configured", list(keys)))
    view.set_signal_keys(KEYS)
    assert view.signal_count() == 5 and view.signals.checked_keys() == KEYS
    assert shown == [("configured", KEYS)] and view.selected == [sorted(KEYS)]  # all shown
    view.signals.tree.topLevelItem(1).child(0).setCheckState(0, Qt.CheckState.Unchecked)  # Berry PPG
    qtbot.waitUntil(lambda: len(view.selected) == 2)
    assert view.selected[-1] == ["Berry:VITALS:spo2", "C23:DATA:S1-D1 760", "C23:DATA:S1-D1 850"]


def test_marker_tiles_their_keys_and_the_flash(view, qtbot):
    view.set_markers([MarkerConfig(1, "Start"), MarkerConfig(2, "Task"), MarkerConfig(12, "Late")])
    tiles = [view.marker_tile(n) for n in (1, 2, 12)]
    assert [(t.name_label.text(), t.key) for t in tiles] == [("Start", "1"), ("Task", "2"), ("Late", "")]
    assert [s.key().toString() for s in view._marker_shortcuts] == ["1", "2"]
    assert view.note_tile.key == "N"
    tiles[1].click()
    assert view.events == [("marker", 2)] and tiles[1].property("flash") is True
    qtbot.waitUntil(lambda: tiles[1].property("flash") is False, timeout=2000)
    view._marker_shortcuts[0].activated.emit()  # key 1
    assert view.events[-1] == ("marker", 1)
    view.set_markers([MarkerConfig(3, "Rest")])  # replaced, with their keys
    assert [s.key().toString() for s in view._marker_shortcuts] == ["3"] and view.marker_tile(1) is None


def test_a_note_keeps_the_time_typing_started(view):
    view.note_tile.click()
    assert view.note_edit.hasFocus()
    QTest.keyClicks(view.note_edit, "subject moved")
    assert view.events == [("note started",)]  # once, at the first character
    QTest.keyClick(view.note_edit, Qt.Key.Key_Return)
    assert view.events[-1] == ("note", "subject moved") and view.note_edit.text() == ""
    QTest.keyClicks(view.note_edit, "oops")
    QTest.keyClick(view.note_edit, Qt.Key.Key_Escape)
    assert view.events[-2:] == [("note started",), ("note cancelled",)] and view.note_edit.text() == ""
    QTest.keyClick(view.note_edit, Qt.Key.Key_Return)  # empty: nothing
    assert view.events[-1] == ("note cancelled",)


def test_recent_markers_newest_first(view):
    view.add_recent("1  Start", when=0)
    view.add_recent("Note: moved")
    recent = view.recent()
    assert recent[0].endswith("Note: moved") and recent[1].endswith("1  Start")
    assert recent[1][:8].count(":") == 2  # HH:MM:SS
    view.clear_recent()
    assert view.recent() == []


def test_banners_for_reconnecting_and_paused(view):
    assert view.reconnect_banner.isHidden() and view.paused_banner.isHidden()
    view.show_reconnecting([("Berry", 2, "14:03:12")], others_recording=True)
    assert view.reconnect_label.text() == (
        "Reconnecting <b>Berry</b> (attempt 2, no data since 14:03:12). The other devices keep recording.")
    view.show_reconnecting([("Berry", None, "14:03:12")], others_recording=False)
    assert view.reconnect_label.text() == "Reconnecting <b>Berry</b> (no data since 14:03:12)."
    view.show_reconnecting([], others_recording=True)
    assert view.reconnect_banner.isHidden()

    view.set_pause_state(True)
    assert not view.paused_banner.isHidden() and "nothing is saved" in view.paused_label.text()
    view.resume_button.click()
    assert view.events == [("resume",)]
    view.set_recording_stats({"is_recording": False})
    assert view.paused_banner.isHidden()


def test_the_side_panel_collapses(view):
    assert view.side_panel.isVisible()
    view.side_panel_button.click()
    assert view.side_panel.isHidden() and view.events == [("side panel", False)]
    view.focus_note()  # the note key brings it back
    assert view.side_panel.isVisible() and view.events[-1] == ("side panel", True)
    view.set_side_panel_visible(False)  # restored from the remembered setting: no event
    assert view.events[-1] == ("side panel", True)


def test_the_plot_settings(view):
    columns, rates, grids = [], [], []
    view.plot_panel.set_columns = columns.append
    view.column_buttons.disconnect()
    view.column_buttons.idClicked.connect(view.plot_panel.set_columns)
    view.frame_rate_changed.connect(rates.append)
    view.grid_toggled.connect(grids.append)
    assert view.columns() == 2 and view.frame_rate() == 10 and view.grid_button.isChecked()
    view.column_buttons.button(3).click()
    view.fps_buttons.button(20).click()
    view.grid_button.click()
    assert columns == [3] and rates == [20] and grids == [False]
    assert view.plot_panel.frame_rate == 20 and not view.plot_panel._grid
    assert view.x_window_spin.suffix() == " s" and view.x_window_spin.value() == 20.0
    view.set_frame_rate(7)  # not offered: the default
    view.set_grid(True)  # restored from the remembered setting: no event
    assert view.frame_rate() == 10 and grids == [False]


def test_y_scale_per_stream_from_the_signals(view, monkeypatch):
    view.set_signal_keys(KEYS)
    shown = []
    monkeypatch.setattr("src.gui.views.recording_view.QMenu.exec", lambda menu, at: shown.append(menu))
    view.signals.menu_requested.emit(["Berry:PPG", "Berry:VITALS"], "", view.mapToGlobal(view.rect().center()))
    assert len(shown) == 1 and "Symmetric around zero" in [a.text() for a in shown[0].actions()]
    menu = view.y_scale_menu(["Berry:PPG"])
    actions = [a for a in menu.actions() if a.text() and not a.isSeparator()]
    assert [a.text() for a in actions][-3:] == ["Auto", "Symmetric around zero", "Fixed at the current range"]
    assert actions[-3].isChecked()
    actions[-2].trigger()
    assert view.plot_panel.y_mode("Berry:PPG") == "symmetric" and view.plot_panel.y_mode("Berry:VITALS") == "auto"


def test_grid_or_stacked(view):
    views = []
    view.view_changed.connect(views.append)
    assert view.plot_view() == "grid" and view.grid_button.text() == "Time lines"
    view.view_buttons.button(1).click()
    assert views == ["stacked"] and view.plot_panel.view == "stacked" and view.plot_view() == "stacked"
    assert not any(button.isEnabled() for button in view.column_buttons.buttons())  # columns: grid only
    view.set_plot_view("grid")  # restored from the remembered setting: no event
    assert views == ["stacked"] and view.plot_panel.view == "grid"
    assert all(button.isEnabled() for button in view.column_buttons.buttons())
    view.set_plot_view("unknown")
    assert view.plot_view() == "grid"


def test_the_plots_take_the_theme_font(view):
    """The plots' labels and ticks use the UI font, small."""
    font = view.plot_panel._figure.font()
    assert font.pointSizeF() == theme.PLOT_POINT_SIZE
    assert font.families() == theme.UI_FAMILIES
