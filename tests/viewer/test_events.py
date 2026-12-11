"""Markers, notes and the recorder's events in the viewer: lines inside the window, shaded spans,
groups shown or hidden, the overview's ticks, the list of events, and the Events switch."""
import numpy as np
import pytest
from PyQt6.QtCore import QPointF
from PyQt6.QtWidgets import QScrollArea

from src.recording_io import MARKER, NOTE, PAUSE, SLOW, STALL, SYSTEM, Event, Span, StreamData, open_session
from src.ui_common.plots import GAP_COLOR, PAUSE_COLOR, SLOW_COLOR
from src.ui_common.ui_state import UiState
from src.viewer.event_list import EventList
from src.viewer.overview import OverviewBar
from src.viewer.plot_panel import ReviewPlotPanel, drawn_as_line
from src.viewer.session_window import SessionWindow
from tests.recordings import START, write_session

KEYS = ["Dev:DATA:a", "Other:PPG:p"]
EVENTS = [
    Event(START + 5, MARKER, "marker", 1, "start", label="1 start", description="Marker 1 start"),
    Event(START + 12, NOTE, "note", 0, "moved", label="N", description="Note: moved"),
    Event(START + 20, SYSTEM, "pause", 0, "", description="Paused"),
    Event(START + 25, SYSTEM, "resume", 0, "", description="Resumed"),
    Event(START + 30, SYSTEM, "reconnect", 2, "Dev: soft restore", label="Reconnect 2",
          description="Reconnect attempt 2: Dev: soft restore"),
    Event(START + 50, MARKER, "device_marker", 7, "7", label="7", description="Device marker 7"),
]
SPANS = [Span(START + 20, START + 25, PAUSE), Span(START + 32, START + 40, STALL, "Dev:DATA"),
         Span(START + 41, START + 45, SLOW, "Other:PPG")]


def test_which_events_are_lines():
    assert [drawn_as_line(event) for event in EVENTS] == [True, True, False, False, True, True]


@pytest.fixture
def panel(qtbot):
    area = QScrollArea()
    area.setWidgetResizable(True)
    panel = ReviewPlotPanel()
    area.setWidget(panel)
    area.resize(1000, 600)
    qtbot.addWidget(area)
    panel.set_session(START, (START, START + 60), KEYS)
    area.show()
    panel.set_selected_signals(KEYS)
    panel.set_window(START, START + 15)
    qtbot.waitUntil(lambda: all(panel.plot(key) is not None for key in KEYS))
    panel.set_events(EVENTS, SPANS)
    return panel


def labels_on(panel, key):
    return sorted(line.label.format for line in panel._event_lines[key].values())


def test_lines_exist_only_for_the_events_in_the_window(panel):
    assert labels_on(panel, "Dev:DATA:a") == ["1 start", "N"]
    panel.set_window(START + 26, START + 60)
    assert labels_on(panel, "Dev:DATA:a") == ["7", "Reconnect 2"]  # the pause is shaded, not a line
    assert labels_on(panel, "Other:PPG:p") == ["7", "Reconnect 2"]


def test_groups_can_be_hidden(panel):
    panel.set_window(START, START + 60)
    panel.set_event_groups({NOTE})
    assert labels_on(panel, "Dev:DATA:a") == ["N"]
    assert panel._shades["Dev:DATA:a"].spans() == []  # recorder events hidden: no pause, no stall
    panel.set_event_groups(set())
    assert panel.event_line_count("Dev:DATA:a") == 0 and panel.event_groups() == set()


def test_pauses_shade_every_plot_stalls_and_slow_rates_their_stream(panel):
    assert panel._shades["Dev:DATA:a"].spans() == [(START + 20, START + 25, PAUSE_COLOR),
                                                   (START + 32, START + 40, GAP_COLOR)]
    assert panel._shades["Other:PPG:p"].spans() == [(START + 20, START + 25, PAUSE_COLOR),
                                                    (START + 41, START + 45, SLOW_COLOR)]


def test_the_hover_names_the_event_under_the_pointer(panel):
    panel.set_stream_data("Dev:DATA", StreamData(np.arange(START, START + 60, 0.1),
                                                 np.zeros((600, 1), dtype=np.float32)), ["Dev:DATA:a"])
    view = panel.plot("Dev:DATA:a").getViewBox()
    panel._on_mouse_moved(view.mapViewToScene(QPointF(START + 12.0, 0.0)))  # on the note's line
    assert panel.value_label("Dev:DATA:a").endswith("· Note: moved")
    assert panel.event_at("Dev:DATA:a", START + 9.0) is None  # far from every line


def test_stacked_plots_get_the_lines_too(panel, qtbot):
    panel.set_view("stacked")
    qtbot.waitUntil(lambda: panel.plot("Dev:DATA") is not None)
    assert labels_on(panel, "Dev:DATA") == ["1 start", "N"]


# ── the overview and the list ─────────────────────────────────────────────


def test_the_overview_ticks_events_and_shades_pauses(qtbot):
    bar = OverviewBar()
    qtbot.addWidget(bar)
    bar.set_session(START, (START, START + 60))
    bar.set_events(EVENTS, SPANS, {MARKER, NOTE, SYSTEM})
    assert bar.tick_count() == 4 and bar.shade.spans() == [(START + 20, START + 25, PAUSE_COLOR)]
    bar.set_events(EVENTS, SPANS, {MARKER})
    assert bar.tick_count() == 2 and bar.shade.spans() == []
    assert bar._ticks[0].toolTip() == "Marker 1 start"


def test_the_list_shows_the_groups_shown_and_jumps_there(qtbot):
    events = EventList()
    qtbot.addWidget(events)
    events.set_events(EVENTS, START, {MARKER, NOTE, SYSTEM})
    assert events.texts()[:2] == ["00:05.0   Marker 1 start", "00:12.0   Note: moved"]
    assert events.count_label.text() == "6"
    events.set_events(EVENTS, START, {NOTE})
    assert events.texts() == ["00:12.0   Note: moved"] and events.count_label.text() == "1 of 6"
    jumps = []
    events.event_activated.connect(jumps.append)
    events.list.itemClicked.emit(events.list.item(0))
    assert jumps == [START + 12]
    events.set_events(EVENTS, START, set())
    assert events.list.isHidden() and not events.empty_label.isHidden()


# ── the session window ────────────────────────────────────────────────────


@pytest.fixture
def window(qtbot, tmp_path):
    made = []

    def make(state=None):
        w = SessionWindow(open_session(write_session(tmp_path / f"rec{len(made)}", seconds=60.0)), ui_state=state)
        qtbot.addWidget(w)
        w.show()
        qtbot.waitUntil(lambda: not w.is_loading(), timeout=10_000)
        made.append(w)
        return w

    yield make
    for w in made:
        w.loader.stop()


def test_the_events_switch_and_its_groups(window):
    w = window()
    assert w.shown_event_groups() == {MARKER, NOTE, SYSTEM} and len(w.event_list.texts()) == 5
    w.event_group_actions[SYSTEM].setChecked(False)
    assert w.plot_panel.event_groups() == {MARKER, NOTE}
    assert [t.split("   ")[1] for t in w.event_list.texts()] == ["Marker 1 start", "Note: moved", "Device marker 7"]
    w.events_button.click()  # all off
    assert w.shown_event_groups() == set() and w.plot_panel.event_groups() == set()
    assert w.overview.tick_count() == 0 and not w.event_groups_button.isEnabled()
    w.events_button.click()
    assert w.shown_event_groups() == {MARKER, NOTE}  # the groups chosen come back


def test_a_click_in_the_list_centres_the_window_there(window):
    w = window()
    w.set_window(START, START + 10)
    w.event_list.list.itemClicked.emit(w.event_list.list.item(4))  # the device marker at 40 s
    assert w.window() == pytest.approx((START + 35, START + 45))


def test_the_events_shown_are_remembered(window, tmp_path):
    state = UiState(tmp_path / "state.ini")
    first = window(state)
    first.event_group_actions[NOTE].setChecked(False)
    first.events_button.click()
    first.close()
    second = window(state)
    assert not second.events_button.isChecked() and not second.event_group_actions[NOTE].isChecked()
    assert second.event_group_actions[MARKER].isChecked() and second.shown_event_groups() == set()
    second.events_button.click()
    assert second.shown_event_groups() == {MARKER, SYSTEM}


def test_the_recorded_pause_is_shaded_in_the_session_window(window):
    w = window()
    (pause,) = w.reader.session.spans
    assert pause.kind == PAUSE and (pause.start, pause.end) == (START + 20, START + 25)
    key = w.plot_panel.selected_signals()[0]
    assert (START + 20, START + 25, PAUSE_COLOR) in w.plot_panel._shades[key].spans()
