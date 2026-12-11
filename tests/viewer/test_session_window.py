"""The session window around the plots: the time window (length, arrows, keys, whole recording,
the overview), the view settings remembered, the signals' menu and the overview's signal."""
import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from src.recording_io import open_session
from src.ui_common.ui_state import UiState
from src.viewer.session_window import DEFAULT_WINDOW_S, SessionWindow
from tests.recordings import START, write_session


@pytest.fixture
def make(qtbot, tmp_path):
    windows = []

    def factory(ui_state=None, **session):
        window = SessionWindow(open_session(write_session(tmp_path / f"rec{len(windows)}", **session)),
                               ui_state=ui_state)
        qtbot.addWidget(window)
        window.resize(1400, 850)
        window.show()
        qtbot.waitUntil(lambda: not window.is_loading(), timeout=10_000)
        windows.append(window)
        return window

    yield factory
    for window in windows:
        window.loader.stop()


def test_it_opens_on_the_first_seconds(make):
    window = make(seconds=120.0)
    assert window.window() == (START, START + DEFAULT_WINDOW_S)
    assert window.window_spin.value() == DEFAULT_WINDOW_S
    assert window.position_label.text() == "00:00 – 00:30 of 02:00"
    assert not window.back_button.isEnabled() and window.forward_button.isEnabled()
    assert window.overview.window() == pytest.approx((START, START + DEFAULT_WINDOW_S))


def test_a_short_session_is_shown_whole(make):
    window = make(seconds=10.0, events=[])  # events may reach further than the samples
    low, high = window.reader.session.time_range()
    assert window.window() == (low, high)


def test_arrows_keys_zoom_and_whole_recording(make, qtbot):
    window = make(seconds=120.0)
    window.forward_button.click()
    assert window.window() == pytest.approx((START + 7.5, START + 37.5))
    window.step(-1.0)
    assert window.window() == pytest.approx((START, START + 30))  # not before the start
    window.plot_area.setFocus()
    QTest.keyClick(window.plot_area, Qt.Key.Key_PageDown)
    assert window.window() == pytest.approx((START + 30, START + 60))
    QTest.keyClick(window.plot_area, Qt.Key.Key_End)
    assert window.window() == pytest.approx((START + 90, START + 120))
    QTest.keyClick(window.plot_area, Qt.Key.Key_Minus)  # zoom out, kept inside
    assert window.window() == pytest.approx((START + 60, START + 120))
    QTest.keyClick(window.plot_area, Qt.Key.Key_Plus)
    assert window.window() == pytest.approx((START + 75, START + 105))
    QTest.keyClick(window.plot_area, Qt.Key.Key_Home)
    assert window.window()[0] == pytest.approx(START)
    window.whole_button.click()
    assert window.window() == window.reader.session.time_range()
    assert window.position_label.text().endswith("of 02:00")


def test_the_window_length_keeps_its_middle(make):
    window = make(seconds=120.0)
    window.set_window(START + 40, START + 60)
    window.window_spin.setValue(8.0)
    assert window.window() == pytest.approx((START + 46, START + 54))
    assert window.position_label.text() == "00:46.0 – 00:54.0 of 02:00"  # tenths in a short window


def test_the_overview_and_the_plots_move_together(make):
    window = make(seconds=120.0)
    window.overview.region.setRegion((START + 50, START + 70))
    assert window.window() == pytest.approx((START + 50, START + 70))
    view = window.plot_panel.plot(window.plot_panel.selected_signals()[0]).getViewBox()
    view.setXRange(START + 80, START + 90, padding=0.0)
    view.sigRangeChangedManually.emit(view.state["mouseEnabled"])
    assert window.overview.window() == pytest.approx((START + 80, START + 90))
    assert window.window_spin.value() == pytest.approx(10.0)


def test_the_overview_shows_the_first_ticked_signal_or_the_one_chosen(make):
    window = make()
    assert window.overview_signal() == "C23:DATA:S1-D1 760" and window.overview.signal_key == "C23:DATA:S1-D1 760"
    menu = window.signal_menu(["Berry:PPG"], "Berry:PPG:pleth")
    show = next(a for a in menu.actions() if a.text() == "Show in overview")
    assert not show.isChecked()
    show.trigger()
    assert window.overview.signal_key == "Berry:PPG:pleth" and len(window.overview.curve.getData()[0]) > 0
    stream_menu = window.signal_menu(["Berry:PPG"])  # a stream's row: only its Y scale
    assert [a.text() for a in stream_menu.actions() if a.text()][-3:] == [
        "Auto", "Symmetric around zero", "Fixed at the current range"]
    assert "Show in overview" not in [a.text() for a in stream_menu.actions()]
    next(a for a in stream_menu.actions() if a.text() == "Symmetric around zero").trigger()
    assert window.plot_panel.y_mode("Berry:PPG") == "symmetric"


def test_ticking_signals_updates_the_plots(make, qtbot):
    window = make()
    window.signals.clear_all_button.click()
    assert window.plot_panel.selected_signals() == [] and not window.plot_panel.empty_label.isHidden()
    window.signals.select_all_button.click()
    assert window.plot_panel.selected_signals() == window.reader.session.signal_keys()


def test_view_columns_time_lines_and_window_length_are_remembered(make, tmp_path):
    state = UiState(tmp_path / "state.ini")
    first = make(state, seconds=120.0)
    first.view_buttons.button(1).click()
    assert first.plot_panel.view == "stacked" and not first.column_buttons.button(3).isEnabled()
    first.set_plot_view("grid")
    first.column_buttons.button(3).click()
    first.grid_button.click()
    first.window_spin.setValue(12.0)
    first.close()
    second = make(state, seconds=120.0)
    assert second.plot_panel.view == "grid" and second.column_buttons.checkedId() == 3
    assert second.plot_panel._columns == 3 and not second.grid_button.isChecked()
    assert second.window() == pytest.approx((START, START + 12.0))


def test_the_side_panel_folds_away(make):
    window = make()
    window.side_panel_button.click()
    assert window.side_panel.isHidden()
    window.toggle_side_panel()
    assert not window.side_panel.isHidden()
