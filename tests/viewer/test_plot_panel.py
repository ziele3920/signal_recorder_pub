"""The viewer's plots: gaps, the grid and stacked views, plots made when in view, one time window
for all, the mouse moving it, Y fitted to the window per mode, the hover readout, colours."""
import numpy as np
import pytest
from PyQt6.QtCore import QPointF
from PyQt6.QtWidgets import QScrollArea

from src.recording_io import StreamData
from src.ui_common.plots import GAP_COLOR, VIEW_STACKED, Y_FIXED, Y_SYMMETRIC, PlotSlot, lane_grid
from src.viewer.plot_panel import GAP_MIN_S, ReviewPlotPanel, find_gaps, with_breaks

START = 100.0
KEYS = ["Dev:DATA:a", "Dev:DATA:b", "Other:PPG:p"]


def data(start=START - 5, stop=START + 60, rate=10.0, columns=2, gap=None):
    times = np.arange(start, stop, 1 / rate)
    if gap is not None:
        times = times[(times < gap[0]) | (times > gap[1])]
    values = np.column_stack([np.sin(times * (i + 1)) * (i + 1) for i in range(columns)]).astype(np.float32)
    return StreamData(times, values)


def test_gaps_are_where_samples_stop_for_a_while():
    times = np.concatenate([np.arange(0, 10, 0.1), np.arange(12, 20, 0.1)])
    assert find_gaps(times).tolist() == [99]
    assert find_gaps(np.arange(0, 1, 0.1)).tolist() == []  # a regular stream
    slow = np.array([0.0, 0.2, 0.4, 0.8, 1.0])  # a step of 2 periods: no gap (at least GAP_MIN_S)
    assert find_gaps(slow).tolist() == [] and GAP_MIN_S == 0.5
    times, values, spans = with_breaks(StreamData(np.array([0.0, 0.1, 0.2, 5.0, 5.1]),
                                                  np.arange(10, dtype=np.float32).reshape(5, 2)))
    assert spans == [(0.2, 5.0)] and len(times) == 6 and np.isnan(values[3]).all()
    assert np.all(np.diff(times) > 0)  # still sorted


@pytest.fixture
def scroll(qtbot):
    area = QScrollArea()
    area.setWidgetResizable(True)
    panel = ReviewPlotPanel()
    area.setWidget(panel)
    area.resize(1000, 700)
    qtbot.addWidget(area)
    panel.set_session(START, (START - 5, START + 60), KEYS, {"Dev:DATA:a": "V"}, unix_offset=0.0)
    area.show()
    area.panel = panel
    return area


@pytest.fixture
def panel(scroll, qtbot):
    panel = scroll.panel
    panel.set_selected_signals(KEYS)
    panel.set_window(START, START + 20)
    qtbot.waitUntil(lambda: all(panel.plot(key) is not None for key in KEYS))
    return panel


def test_plots_show_one_window_with_the_data_fitted(panel):
    panel.set_stream_data("Dev:DATA", data(), KEYS[:2])
    assert panel.value_label("Other:PPG:p") == "reading…"  # its stream is not read yet
    panel.set_window(START + 10, START + 15)
    for key in ("Dev:DATA:a", "Dev:DATA:b"):
        (left, right), (low, high) = panel.plot(key).getViewBox().viewRange()
        assert (left, right) == pytest.approx((START + 10, START + 15))
    low, high = panel.plot("Dev:DATA:b").getViewBox().viewRange()[1]
    assert low < -1.9 and high > 1.9 and high - low < 6  # its own range, tidy, with some room
    assert panel.window() == (START + 10, START + 15)


def test_curves_are_drawn_at_screen_resolution(panel):
    panel.set_stream_data("Dev:DATA", data(rate=1000.0), KEYS[:2])
    curve = panel.curve("Dev:DATA:a")
    assert curve.opts["autoDownsample"] and curve.opts["clipToView"]  # after addItem, which resets them


def test_moving_a_plot_with_the_mouse_moves_every_plot(panel):
    moved = []
    panel.window_changed.connect(lambda left, right: moved.append((left, right)))
    view = panel.plot("Dev:DATA:a").getViewBox()
    view.setXRange(START + 30, START + 40, padding=0.0)
    view.sigRangeChangedManually.emit(view.state["mouseEnabled"])
    assert moved == [pytest.approx((START + 30, START + 40))]
    assert panel.plot("Other:PPG:p").getViewBox().viewRange()[0] == pytest.approx([START + 30, START + 40])
    panel.set_window(START, START + 5)  # set by the program: not reported
    assert len(moved) == 1


def test_the_mouse_moves_the_window_in_time_only_within_the_recording(panel):
    view = panel.plot("Dev:DATA:a").getViewBox()
    assert view.state["mouseEnabled"] == [True, False]
    assert (view.state["limits"]["xLimits"]) == [START - 5, START + 60]


def test_gaps_break_the_curve_and_are_shaded(panel):
    panel.set_stream_data("Dev:DATA", data(gap=(START + 10, START + 14)), KEYS[:2])
    x, y = panel.curve("Dev:DATA:a").getData()
    assert np.isnan(y).sum() == 1
    assert panel._shades["Dev:DATA:a"].spans() == [(pytest.approx(START + 10, abs=0.1),
                                                    pytest.approx(START + 14, abs=0.1), GAP_COLOR)]
    assert panel.gaps("Dev:DATA")[0][0] == pytest.approx(START + 10, abs=0.1)


def test_y_symmetric_and_fixed_per_stream(panel):
    panel.set_stream_data("Dev:DATA", data(), KEYS[:2])
    panel.set_stream_data("Other:PPG", StreamData(np.arange(START, START + 60, 0.1),
                                                  np.full((600, 1), 5.0, dtype=np.float32) + 0.1), ["Other:PPG:p"])
    panel.set_y_mode("Other:PPG", Y_SYMMETRIC)
    low, high = panel.plot("Other:PPG:p").getViewBox().viewRange()[1]
    assert low == pytest.approx(-high) and high >= 5.1
    assert panel.y_mode("Other:PPG") == Y_SYMMETRIC and panel.y_mode("Dev:DATA") == "auto"
    panel.set_y_mode("Dev:DATA", Y_FIXED)
    fixed = panel.plot("Dev:DATA:b").getViewBox().viewRange()[1]
    panel.set_window(START + 30, START + 31)  # another stretch: the range stays
    assert panel.plot("Dev:DATA:b").getViewBox().viewRange()[1] == pytest.approx(fixed)


def test_columns_and_time_labels_under_the_last_row(panel):
    panel.set_columns(2)
    assert panel._slot_places == {"Dev:DATA:a": (0, 0, False), "Dev:DATA:b": (0, 1, True),
                                  "Other:PPG:p": (1, 0, True)}
    assert panel.plot("Dev:DATA:b").getAxis("bottom").isVisible()
    assert not panel.plot("Dev:DATA:a").getAxis("bottom").isVisible()
    panel.set_columns(9)
    assert {place[1] for place in panel._slot_places.values()} == {0, 1, 2}  # at most 4: here 3 signals


def test_plots_are_made_when_they_come_into_view(scroll, qtbot):
    panel = scroll.panel
    many = [f"Dev:DATA:c{i}" for i in range(30)]
    panel.set_session(START, (START, START + 60), many)
    panel.set_columns(1)
    panel.set_selected_signals(many)
    qtbot.waitUntil(lambda: panel.plot(many[0]) is not None)
    assert panel.plot(many[-1]) is None and isinstance(panel._slots[many[-1]], PlotSlot)
    scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
    qtbot.waitUntil(lambda: panel.plot(many[-1]) is not None)
    assert len(panel.visible_keys()) < 10


def test_stacked_is_a_plot_per_stream_with_a_lane_per_channel(panel, qtbot):
    panel.set_stream_data("Dev:DATA", data(), KEYS[:2])
    panel.set_view(VIEW_STACKED)
    qtbot.waitUntil(lambda: panel.plot("Dev:DATA") is not None)
    plot = panel.plot("Dev:DATA")
    assert panel._layout_keys == ["Dev:DATA", "Other:PPG"] and lane_grid(plot).lanes == 2
    assert sorted(plot.getAxis("left")._tickLevels[0]) == [(0.5, "b"), (1.5, "a")]
    top, bottom = panel.lane_range("Dev:DATA:a"), panel.lane_range("Dev:DATA:b")
    assert 1.0 <= top[0] < top[1] <= 2.0 and 0.0 <= bottom[0] < bottom[1] <= 1.0
    assert panel.view == VIEW_STACKED


def test_unticking_a_signal_drops_its_plot(panel):
    panel.set_selected_signals(KEYS[:1])
    assert panel._layout_keys == KEYS[:1] and panel.plot("Dev:DATA:b") is None
    panel.set_selected_signals([])
    assert not panel.empty_label.isHidden()


def test_hovering_shows_the_time_and_each_plots_value(panel, qtbot):
    panel.set_stream_data("Dev:DATA", data(), KEYS[:2])
    view = panel.plot("Dev:DATA:a").getViewBox()
    at = START + 10.0
    scene = view.mapViewToScene(QPointF(at, 0.0))
    panel._on_mouse_moved(scene)
    assert panel.hovered_key() == "Dev:DATA:a" and panel.hover_time() == pytest.approx(at, abs=0.05)
    hovered = panel.value_label("Dev:DATA:a")
    assert hovered.startswith("00:10.0 (") and hovered.endswith(" V")  # time from start, clock, value + unit
    samples = data()
    nearest = int(np.argmin(np.abs(samples.times - panel.hover_time())))
    assert panel.value_label("Dev:DATA:b") == f"{float(samples.values[nearest, 1]):.4g}"  # no unit known
    assert panel.value_label("Other:PPG:p") == "–"  # not read yet
    panel._hover_pos = None
    panel._update_hover()
    assert panel.value_label("Dev:DATA:a") == ""


def test_a_value_far_from_any_sample_is_not_shown(panel):
    panel.set_stream_data("Dev:DATA", data(gap=(START + 10, START + 14)), KEYS[:2])
    assert panel.value_at("Dev:DATA:a", START + 12) == "–"
    assert panel.value_at("Dev:DATA:a", START + 5) != "–"
    assert panel.value_at("Other:PPG:p", START + 5) == "–"  # not read


def test_time_text_with_and_without_the_time_of_day(panel):
    panel.set_window(START, START + 30)
    assert panel.time_text(START + 75.26).startswith("01:15.3 (")  # tenths in a 30 s window, then the clock
    panel._unix_offset = None
    panel.set_window(START, START + 5)
    assert panel.time_text(START + 1.234) == "00:01.23"


def test_one_hue_per_device(panel):
    a, b, other = (panel._color(key) for key in KEYS)
    assert a != b and a != other
    from PyQt6.QtGui import QColor
    assert QColor(a).hslHue() == QColor(b).hslHue() != QColor(other).hslHue()
