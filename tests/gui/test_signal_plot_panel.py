"""The live plots: buffers, the frame loop on one clock, plots made and updated only on screen,
calm Y scaling, markers inside the window, the light grid, labels inside the plots, colours per
device, shaded gaps and pauses, the hover readout, and the stacked view (a plot per stream, a
lane per channel)."""

from datetime import datetime

import numpy as np
import pytest
from PyQt6.QtCore import QEvent, QPointF
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QScrollArea

from src.ui_common import theme

from src.gui.widgets.signal_plot_panel import DISPLAY_DELAY_S, SignalBuffer, SignalPlotPanel
from src.ui_common.plots import (
    LANE_FILL, LANE_MAX_PX, LANE_MIN_PX, VIEW_GRID, VIEW_STACKED, Y_AUTO, Y_FIXED, Y_SYMMETRIC, LiveCurve, PlotSlot,
    Y_AXIS_WIDTH, ShadeItem, TimeGridItem, lane_grid,
)

KEYS = ["dev:DATA:a", "dev:DATA:b"]
NOW = 1_000_000.0


def test_signal_buffer_append_and_trim():
    buffer = SignalBuffer()
    buffer.append(np.arange(5.0), np.arange(5.0) * 10)
    assert len(buffer) == 5 and buffer.values.tolist() == [0, 10, 20, 30, 40]
    buffer.trim(3)
    assert buffer.timestamps.tolist() == [2, 3, 4]
    buffer.trim(10)  # below the limit: nothing dropped
    assert len(buffer) == 3
    buffer.trim_before(3.5)
    assert buffer.timestamps.tolist() == [4]
    buffer.trim_before(0.0)  # nothing older
    assert len(buffer) == 1


def test_signal_buffer_growth_keeps_data_and_never_changes_handed_out_arrays():
    buffer = SignalBuffer()
    buffer.append(np.arange(1000.0), np.arange(1000.0))
    shown = buffer.timestamps  # what the plot got
    snapshot = shown.copy()
    end = 1000.0
    for _ in range(59):  # many reallocations
        buffer.append(np.arange(end, end + 500), np.arange(end, end + 500))
        buffer.trim(1500)
        end += 500
    assert np.array_equal(shown, snapshot)
    assert len(buffer) == 1500
    assert np.array_equal(buffer.timestamps, np.arange(end - 1500, end))
    assert np.array_equal(buffer.values, buffer.timestamps)


@pytest.fixture
def scroll(qtbot):
    """The panel in a scroll area, shown, on a fixed clock."""
    area = QScrollArea()
    area.setWidgetResizable(True)
    panel = SignalPlotPanel()
    panel._timer.stop()  # frames on demand
    panel._clock = lambda: NOW
    panel._stream_time_offset = lambda stream_id, latest: 0.0  # keep timestamps as given
    area.setWidget(panel)
    area.resize(1000, 600)
    qtbot.addWidget(area)
    area.show()
    area.panel = panel
    yield area


@pytest.fixture
def panel(scroll):
    panel = scroll.panel
    panel.configure_signals(KEYS)
    panel.set_selected_signals(KEYS)
    return panel


def plotted(panel, key):
    x, y = panel._curves[key].getOriginalDataset()
    return list(x), list(y)


def rows(start, stop, step=0.5):
    return np.array([[t, t, -t] for t in np.arange(start, stop, step)])


def test_rows_are_split_per_signal(panel):
    panel.append_device_rows([[t, t, 2 * t] for t in (1.0, 2.0, 3.0)], KEYS)
    assert panel._signal_buffers["dev:DATA:a"].values.tolist() == [1, 2, 3]
    assert panel._signal_buffers["dev:DATA:b"].values.tolist() == [2, 4, 6]
    panel.append_device_rows(np.array([[4.0, 4.0, 8.0]]), KEYS)  # an array batch (from the recording thread)
    assert panel._signal_buffers["dev:DATA:b"].values.tolist() == [2, 4, 6, 8]
    panel.append_device_rows(np.empty((0, 3)), KEYS)  # nothing
    assert len(panel._signal_buffers["dev:DATA:a"]) == 4


def test_ragged_rows_keep_each_value_with_its_signal(panel):
    panel.append_device_rows([[1.0, 10.0, 20.0], [2.0, 11.0], [3.0], [4.0, 13.0, 23.0, 99.0]], KEYS)
    a, b = panel._signal_buffers["dev:DATA:a"], panel._signal_buffers["dev:DATA:b"]
    assert a.timestamps.tolist() == [1, 2, 4] and a.values.tolist() == [10, 11, 13]
    assert b.timestamps.tolist() == [1, 4] and b.values.tolist() == [20, 23]


def test_every_plot_shows_the_same_moment_on_the_clock(panel):
    panel.set_window_seconds(5.0)
    panel.append_device_rows(rows(NOW - 20, NOW), KEYS)
    panel._render_frame()
    right = NOW - DISPLAY_DELAY_S
    for key in KEYS:
        assert panel._plots[key].getViewBox().viewRange()[0] == pytest.approx([right - 5.0, right])
    x, _ = plotted(panel, KEYS[0])
    assert x[0] >= right - 5.0 - 0.5 - 1e-9 and x[-1] == NOW - 0.5  # the window (and a little before)
    assert all(p.getViewBox().linkedView(0) is None for p in panel._plots.values())  # no axis links
    assert panel._curves[KEYS[0]].opts["autoDownsample"] and panel._curves[KEYS[0]].opts["clipToView"]


def test_plots_are_made_and_updated_only_on_screen(scroll, qtbot):
    panel = scroll.panel
    keys = [f"dev:DATA:s{i}" for i in range(40)]
    panel.configure_signals(keys)
    panel.set_selected_signals(keys)
    assert panel._plots == {} and all(isinstance(slot, PlotSlot) for slot in panel._slots.values())
    panel.append_device_rows(np.column_stack([np.arange(NOW - 10, NOW, 0.5)] + [np.ones(20)] * 40), keys)
    panel._render_frame()
    made = set(panel._plots)
    assert 0 < len(made) < 40  # only the first rows
    assert not panel._dirty_signals & made  # those are drawn
    assert set(keys) - made <= panel._dirty_signals  # the others wait
    scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
    qtbot.wait(20)
    panel._render_frame()
    assert keys[-1] in panel._plots and panel._slots[keys[-1]] is panel._plots[keys[-1]]
    assert len(panel._plots) < 40


def test_nothing_is_drawn_while_hidden(panel):
    panel.window().hide()
    panel.append_device_rows(rows(NOW - 5, NOW), KEYS)
    panel._render_frame()
    assert panel._plots == {} or all(key in panel._dirty_signals for key in KEYS)


def test_samples_are_kept_only_as_long_as_they_can_be_shown(panel):
    panel.set_window_seconds(20.0)
    assert panel.retention_seconds == 40.0
    panel.append_device_rows(rows(NOW - 100, NOW), KEYS)
    buffer = panel._signal_buffers[KEYS[0]]
    assert buffer.timestamps[0] >= NOW - 0.5 - 40.0
    panel.set_window_seconds(5.0)
    assert panel.retention_seconds == panel.MIN_RETENTION_S


def test_markers_are_drawn_only_inside_the_window(panel):
    panel.set_window_seconds(10.0)
    panel.append_device_rows(rows(NOW - 10, NOW), KEYS)
    panel.add_marker_line(NOW - 2.0, "1")
    panel._render_frame()
    assert panel.marker_line_count() == 2  # one per plot
    lines = next(iter(panel._marker_lines.values()))
    assert lines[0].value() == NOW - 2.0
    panel.add_marker_line(NOW - 0.1, "2")  # not reached by the display yet (delay) but drawn at the edge
    panel._clock = lambda: NOW + 30.0  # both left the window
    panel._render_frame()
    assert panel.marker_line_count() == 0
    panel._clock = lambda: NOW + 100.0
    panel._render_frame()
    assert panel._marker_records == {}  # forgotten after the retention


def test_a_stream_can_be_symmetric_or_fixed(panel):
    panel.append_device_rows(rows(NOW - 10, NOW), KEYS)
    panel._render_frame()
    panel.set_y_mode("dev:DATA", Y_SYMMETRIC)
    panel._render_frame()
    low, high = panel._plots[KEYS[1]].getViewBox().viewRange()[1]
    assert low == pytest.approx(-high)
    panel.set_y_mode("dev:DATA", Y_FIXED)
    fixed = panel._scalers[KEYS[0]].range
    panel.append_device_rows(np.array([[NOW - 0.4, 1e6, -1e6]]), KEYS)  # far outside
    panel._render_frame()
    assert panel._scalers[KEYS[0]].range == fixed and panel.y_mode("dev:DATA") == Y_FIXED
    panel.set_y_mode("dev:DATA", Y_AUTO)
    panel._render_frame()
    assert panel._scalers[KEYS[0]].range[1] >= 1e6


def test_the_light_grid_and_the_frame_rate(panel):
    panel.append_device_rows(rows(NOW - 10, NOW), KEYS)
    panel._render_frame()
    grid = panel._grids[KEYS[0]]
    assert isinstance(grid, TimeGridItem) and grid.isVisible()
    lines = grid.lines()
    assert 3 <= len(lines) <= 12 and all(float(x).is_integer() for x in lines)
    panel.set_grid(False)
    assert not grid.isVisible()
    panel.set_frame_rate(20)
    assert panel._timer.interval() == 50


def test_clear_signals_shows_the_empty_label(panel):
    panel.set_selected_signals([])
    assert not panel._empty_label.isHidden()
    panel.set_selected_signals(KEYS)
    assert panel._empty_label.isHidden()


def test_columns_put_the_time_labels_under_the_last_row(panel):
    keys = [f"dev:DATA:s{i}" for i in range(5)]
    panel.configure_signals(keys)
    panel.set_selected_signals(keys)
    panel._render_frame()
    bottoms = [k for k in keys if panel._slot_places[k][2]]
    assert bottoms == ["dev:DATA:s3", "dev:DATA:s4"]  # 2 columns: rows 0-2 and 0-1
    panel.set_columns(1)
    assert [k for k in keys if panel._slot_places[k][2]] == ["dev:DATA:s4"]


def test_each_plot_names_its_signal_and_shows_the_latest_value_inside(panel):
    panel.set_signal_units({"dev:DATA:a": "mV", "dev:DATA:b": ""})
    panel.append_device_rows(rows(NOW - 10, NOW), KEYS)
    panel._render_frame()
    plot = panel._plots["dev:DATA:a"]
    assert plot.titleLabel.text == ""  # no title row: the labels are inside the plot
    assert panel.name_label("dev:DATA:a") == "a   dev · DATA"
    assert panel.value_label("dev:DATA:a") == f"{NOW - 0.5:.4g} mV"
    assert panel.value_label("dev:DATA:b") == f"{-(NOW - 0.5):.4g}"  # no unit
    name, value = panel._labels["dev:DATA:a"]
    width = plot.getViewBox().boundingRect().width()
    assert name.pos().x() < width / 2 < value.pos().x()  # top left, top right
    panel.append_device_rows(np.array([[NOW - 0.4, 7.0, np.nan]]), KEYS)
    panel._render_frame()
    assert panel.value_label("dev:DATA:a") == f"{NOW - 0.5:.4g} mV"  # renewed at most 4 times a second
    panel._value_times.clear()
    panel._render_frame()
    assert panel.value_label("dev:DATA:a") == "7 mV"
    assert panel.value_label("dev:DATA:b") == f"{-(NOW - 0.5):.4g}"  # missing at the end: the last real value


def test_one_colour_family_per_device(scroll):
    panel = scroll.panel
    keys = ["c23:DATA:x", "c23:DATA:y", "berry:PPG:pleth", "berry:VITALS:spo2"]
    panel.configure_signals(keys)
    hues = {key: QColor(panel._pen_color_for_signal(key)).hslHue() for key in keys}
    assert abs(hues["c23:DATA:x"] - hues["c23:DATA:y"]) <= 2  # one hue (rounding aside)
    assert abs(hues["berry:PPG:pleth"] - hues["berry:VITALS:spo2"]) <= 2
    assert abs(hues["c23:DATA:x"] - hues["berry:PPG:pleth"]) > 30
    accent = QColor(theme.TOKENS.accent).hslHue()
    assert all(abs(hue - accent) > 30 for hue in hues.values())  # markers stand out
    assert panel._pen_color_for_signal("c23:DATA:x") != panel._pen_color_for_signal("c23:DATA:y")  # shades
    assert panel._PEN_WIDTH == 1  # the fastest to draw


def test_the_plots_take_the_theme_colours(panel):
    panel.append_device_rows(rows(NOW - 10, NOW), KEYS)
    panel._render_frame()
    plot = panel._plots[KEYS[0]]
    assert plot.getAxis("left").textPen().color().name() == theme.TOKENS.muted
    panel.append_device_rows(np.array([[NOW - 0.4, 1e5, 0.001]]), KEYS)  # numbers of other widths
    panel._render_frame()
    assert {panel._plots[key].getAxis("left").width() for key in KEYS} == {Y_AXIS_WIDTH}  # times line up
    assert panel._figure.backgroundBrush().color().name() == theme.TOKENS.surface
    panel.add_marker_line(NOW - 2.0, "1")
    panel._render_frame()
    line = panel._marker_lines[next(iter(panel._marker_lines))][0]
    assert line.pen.color().name() == theme.TOKENS.accent


def test_missing_data_breaks_the_curve_and_is_shaded(panel):
    panel.set_window_seconds(20.0)
    panel.append_device_rows(rows(NOW - 20, NOW - 10), KEYS)  # every 0.5 s
    panel.append_device_rows(rows(NOW - 10, NOW - 9), KEYS)  # on time: no gap
    panel.append_device_rows(rows(NOW - 5, NOW), KEYS)  # 4.5 s missing
    assert panel.gap_spans("dev:DATA") == [(NOW - 9.5, NOW - 5)]
    panel._render_frame()
    x, y = plotted(panel, KEYS[0])
    assert np.isnan(y[x.index(next(t for t in x if NOW - 9.5 < t < NOW - 5))])  # the curve breaks there
    shade = panel._shades[KEYS[0]]
    assert isinstance(shade, ShadeItem) and shade.isVisible()
    assert [(s, e) for s, e, _ in shade.spans()] == [(NOW - 9.5, NOW - 5)]
    panel._clock = lambda: NOW + 100.0
    panel._render_frame()
    assert panel.gap_spans("dev:DATA") == []  # forgotten after the retention
    assert not shade.isVisible()  # nothing to shade: not painted at all


def test_a_stalled_stream_is_shaded_until_it_sends_again(panel):
    panel.append_device_rows(rows(NOW - 10, NOW - 3), KEYS)
    panel.set_stream_stalled("dev:DATA", True)
    panel.set_stream_stalled("dev:DATA", True)  # again: from the same moment
    assert [(s, e) for s, e, _ in panel._shade_spans(KEYS[0])] == [(NOW - 3.5, NOW)]
    panel.set_stream_stalled("dev:DATA", False)
    assert panel._shade_spans(KEYS[0]) == []


def test_pauses_are_shaded(panel):
    times = iter([NOW - 6.0, NOW - 2.0])
    panel._clock = lambda: next(times)
    panel.set_paused(True)
    panel.set_paused(False)
    panel._clock = lambda: NOW
    ((start, end, color),) = panel._shade_spans(KEYS[1])  # every stream
    assert (start, end) == (NOW - 6.0, NOW - 2.0) and color.name() == theme.TOKENS.warn
    panel.set_paused(True)
    assert panel._shade_spans(KEYS[1])[-1][:2] == (NOW, NOW)  # still paused: up to now


def test_hovering_shows_the_time_and_every_plots_value_there(panel):
    panel.set_signal_units({"dev:DATA:a": "mV"})
    panel.set_window_seconds(10.0)
    panel.append_device_rows(rows(NOW - 10, NOW), KEYS)
    panel._render_frame()
    view = panel._plots[KEYS[0]].getViewBox()
    at = NOW - 5.0
    scene = view.mapViewToScene(QPointF(at, sum(view.viewRange()[1]) / 2))
    panel._on_mouse_moved(scene)
    assert panel.hover_time() == pytest.approx(at, abs=0.05)
    clock = datetime.fromtimestamp(panel.hover_time())
    assert panel.value_label(KEYS[0]) == f"{clock:%H:%M:%S}.{clock.microsecond // 100000}   {at:.4g} mV"
    assert panel.value_label(KEYS[1]) == f"{-at:.4g}"  # the other plot: its value at that time
    lines = [panel._hover_lines[key] for key in KEYS]
    assert all(line.isVisible() and line.value() == pytest.approx(at, abs=0.05) for line in lines)
    panel.eventFilter(panel._figure.viewport(), QEvent(QEvent.Type.Leave))
    assert panel.hover_time() is None and not any(line.isVisible() for line in lines)
    assert panel.value_label(KEYS[0]) == f"{NOW - 0.5:.4g} mV"  # back to the latest
    panel._on_mouse_moved(QPointF(-100, -100))  # outside every plot
    assert panel.hover_time() is None


STACKED_KEYS = ["dev:DATA:a", "dev:DATA:b", "dev:OTHER:c"]


@pytest.fixture
def stacked(scroll):
    panel = scroll.panel
    panel.configure_signals(STACKED_KEYS)
    panel.set_view(VIEW_STACKED)
    panel.set_selected_signals(STACKED_KEYS)
    return panel


def test_stacked_is_one_plot_per_stream_with_a_lane_per_channel(stacked):
    assert stacked.view == VIEW_STACKED
    assert stacked._layout_keys == ["dev:DATA", "dev:OTHER"]
    assert [stacked._slot_places[k] for k in stacked._layout_keys] == [(0, 0, False), (1, 0, True)]
    stacked.set_columns(3)  # columns are for the grid
    assert {place[1] for place in stacked._slot_places.values()} == {0}
    stacked.append_device_rows(rows(NOW - 10, NOW), STACKED_KEYS[:2])
    stacked._render_frame()
    plot = stacked._plots["dev:DATA"]
    assert plot.getViewBox().viewRange()[1] == pytest.approx([0, 2])  # two lanes
    ticks = plot.getAxis("left")._tickLevels[0]
    assert sorted(ticks) == [(0.5, "b"), (1.5, "a")]  # names on the left, the first on top
    assert lane_grid(plot) is not None and lane_grid(plot).lanes == 2
    curves = [c for c in plot.listDataItems() if isinstance(c, LiveCurve)]
    assert len(curves) == 2 and stacked.name_label("dev:DATA") == "dev · DATA"


def test_each_channel_is_scaled_into_its_lane(stacked):
    stacked.append_device_rows(rows(NOW - 10, NOW), STACKED_KEYS[:2])  # a = t (huge), b = -t
    stacked._render_frame()
    for key, lane_low in (("dev:DATA:a", 1.0), ("dev:DATA:b", 0.0)):
        low, high = stacked.lane_bounds(key)
        assert lane_low <= low < high <= lane_low + 1  # inside its lane
        assert high - low == pytest.approx(LANE_FILL)
        x, y = plotted(stacked, key)
        assert y[-1] == pytest.approx(NOW - 0.5 if key.endswith("a") else -(NOW - 0.5))  # the data itself unchanged


def test_only_the_lanes_on_screen_are_drawn(scroll, qtbot):
    panel = scroll.panel
    keys = [f"dev:DATA:s{i}" for i in range(60)]
    panel.configure_signals(keys)
    panel.set_view(VIEW_STACKED)
    panel.set_selected_signals(keys)
    panel.append_device_rows(np.column_stack([np.arange(NOW - 10, NOW, 0.5)] + [np.ones(20)] * 60), keys)
    panel._render_frame()
    panel._render_frame()  # the plot is laid out
    shown = [key for key in keys if panel._curves[key].isVisible()]
    assert 0 < len(shown) < 60 and shown[0] == keys[0]
    assert set(keys) - set(shown) <= panel._dirty_signals  # the others wait
    assert panel._slot_heights["dev:DATA"] >= 60 * LANE_MIN_PX
    scroll.verticalScrollBar().setValue(scroll.verticalScrollBar().maximum())
    qtbot.wait(20)
    panel._render_frame()
    assert panel._curves[keys[-1]].isVisible() and keys[-1] not in panel._dirty_signals
    assert not panel._curves[keys[0]].isVisible()


def test_lanes_fit_the_screen(stacked, scroll, qtbot):
    stacked._render_frame()
    lane = (stacked._slot_heights["dev:DATA"] - 10) / 2
    assert LANE_MIN_PX <= lane <= LANE_MAX_PX
    scroll.resize(1000, 300)  # a lower screen: lower lanes
    qtbot.wait(20)
    stacked._render_frame()
    assert (stacked._slot_heights["dev:DATA"] - 10) / 2 < lane


def test_hovering_a_lane_names_it(stacked):
    stacked.set_signal_units({"dev:DATA:b": "mV"})
    stacked.append_device_rows(rows(NOW - 10, NOW), STACKED_KEYS[:2])
    stacked._render_frame()
    stacked._render_frame()
    view = stacked._plots["dev:DATA"].getViewBox()
    at = NOW - 5.0
    stacked._on_mouse_moved(view.mapViewToScene(QPointF(at, 0.5)))  # the lower lane: b
    assert stacked.hovered_lane() == "dev:DATA:b"
    clock = datetime.fromtimestamp(stacked.hover_time())
    assert stacked.value_label("dev:DATA") == f"{clock:%H:%M:%S}.{clock.microsecond // 100000}   b: {-at:.4g} mV"
    assert stacked._hover_lines["dev:OTHER"].isVisible()  # the line on every plot
    stacked.eventFilter(stacked._figure.viewport(), QEvent(QEvent.Type.Leave))
    assert stacked.value_label("dev:DATA") == "" and stacked.hovered_lane() is None


def test_gaps_pauses_and_markers_in_the_stacked_view(stacked):
    stacked.set_window_seconds(20.0)
    stacked.append_device_rows(rows(NOW - 20, NOW - 10), STACKED_KEYS[:2])
    stacked.append_device_rows(rows(NOW - 5, NOW), STACKED_KEYS[:2])
    stacked.add_marker_line(NOW - 2.0, "1")
    stacked._render_frame()
    shade = stacked._shades["dev:DATA"]
    assert shade.isVisible() and [(s, e) for s, e, _ in shade.spans()] == [(NOW - 10.5, NOW - 5)]
    assert not stacked._shades["dev:OTHER"].isVisible()  # another stream
    assert stacked.marker_line_count() == 2  # one per plot


def test_switching_views_and_signals(stacked):
    stacked.append_device_rows(rows(NOW - 10, NOW), STACKED_KEYS[:2])
    stacked._render_frame()
    stacked.set_selected_signals(STACKED_KEYS[:1] + STACKED_KEYS[2:])  # b off: a lane less
    stacked._render_frame()
    assert stacked._plots["dev:DATA"].getViewBox().viewRange()[1] == pytest.approx([0, 1])
    assert "dev:DATA:b" not in stacked._curves
    stacked.set_view(VIEW_GRID)
    assert stacked._layout_keys == ["dev:DATA:a", "dev:OTHER:c"] and "dev:DATA" not in stacked._plots
    stacked._render_frame()
    assert set(stacked._plots) == {"dev:DATA:a", "dev:OTHER:c"}
    assert plotted(stacked, "dev:DATA:a")[1][-1] == NOW - 0.5  # the data kept
    stacked.set_view("something else")  # not a view: the grid
    assert stacked.view == VIEW_GRID

