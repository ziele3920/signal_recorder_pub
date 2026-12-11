"""The parts every signal plot is made of: tidy ranges, the calm Y scaler, names, colours per
device, the time axis' labels, lanes, the plot's look, its corner labels and marker lines."""
from datetime import datetime

import numpy as np
import pytest
from PyQt6.QtCore import QPointF
from PyQt6.QtGui import QColor
import pyqtgraph as pg

from src.ui_common import theme
from src.ui_common.plots import (
    LANE_FILL, STACKED_AXIS_WIDTH, Y_AXIS_WIDTH, Y_FIXED, Y_SYMMETRIC, TimeAxisItem, YScaler, clock_label,
    corner_labels, lane_grid, lane_name, lane_transform, make_plot_item, marker_line, nice_bounds, nice_step,
    place_corner_labels, signal_color, stream_of, visible_extent,
)


@pytest.mark.parametrize("span, step", [(10, 1), (9.3, 1), (0.42, 0.05), (130, 20), (2000, 200)])
def test_tidy_steps(span, step):
    assert nice_step(span) == pytest.approx(step)


def test_tidy_bounds():
    assert nice_bounds(0.13, 0.87) == pytest.approx((0.1, 0.9))
    assert nice_bounds(-3.2, 47.0) == pytest.approx((-10, 50))


def test_y_grows_at_once_and_shrinks_slowly_to_a_tidy_range():
    scaler = YScaler()
    first = scaler.update(0.0, 1.0)
    assert first[0] <= -0.08 and first[1] >= 1.08  # headroom, tidy
    assert scaler.update(0.0, 1.0) is None  # unchanged: the axis is left alone
    grown = scaler.update(0.0, 5.0)
    assert grown[1] >= 5.0  # at once
    steps = [scaler.update(0.0, 1.0) for _ in range(40)]
    changes = [s for s in steps if s is not None]
    assert len(changes) > 3  # several frames, not one jump
    assert changes[0][1] > changes[-1][1] and scaler.range == pytest.approx(first)  # settles on the tidy range
    assert scaler.update(None, None) is None  # nothing to show: keep


def test_y_symmetric_and_fixed():
    scaler = YScaler()
    scaler.set_mode(Y_SYMMETRIC)
    low, high = scaler.update(0.2, 3.0)
    assert low == -high and high >= 3.0
    scaler.set_mode(Y_FIXED, (-1.0, 1.0))
    assert scaler.update(-50, 50) == (-1.0, 1.0) and scaler.update(-50, 50) is None
    flat = YScaler()
    low, high = flat.update(5.0, 5.0)  # a flat signal still gets a range around it
    assert low < 5.0 < high


def test_names_of_streams_and_lanes():
    assert stream_of("dev:DATA:S1-D1 760") == "dev:DATA" and stream_of("dev:DATA") == "dev:DATA"
    assert lane_name("dev:DATA:S1-D1 760") == "S1-D1 760"
    assert lane_name("dev:VITALS:perfusion_index_real") == "perfusion_index…"


def test_visible_extent_ignores_missing_values():
    times = np.arange(10.0)
    values = np.array([5, 1, np.nan, 7, 3, 9, 0, 2, 4, 8], dtype=float)
    assert visible_extent(times, values, 1.0, 5.0) == (1.0, 7.0)  # samples 1-4, the gap skipped
    assert visible_extent(times, values, 20.0, 30.0) == (None, None)


def test_a_device_is_one_hue_its_channels_shades_of_it():
    first, second = QColor(signal_color(0, 0)), QColor(signal_color(0, 1))
    other = QColor(signal_color(1, 0))
    assert first.hslHue() == second.hslHue() != other.hslHue()
    assert first.lightness() != second.lightness()
    assert signal_color(6, 4) == signal_color(0, 0)  # hues and shades repeat


def test_the_time_axis_labels_come_from_its_formatter(qapp):
    clock = TimeAxisItem(orientation="bottom")
    assert clock.tickStrings([0.0], 1, 1) == [datetime.fromtimestamp(0.0).strftime("%H:%M:%S")]
    assert clock_label(3600.0) == datetime.fromtimestamp(3600.0).strftime("%H:%M:%S")
    elapsed = TimeAxisItem(orientation="bottom", formatter=lambda value: f"{value:.0f} s")
    assert elapsed.tickStrings([0.0, 90.0], 1, 1) == ["0 s", "90 s"]
    broken = TimeAxisItem(orientation="bottom", formatter=lambda value: datetime.fromtimestamp(value).isoformat())
    assert broken.tickStrings([1e20], 1, 1) == [""]  # a value the formatter can't take: no label


def test_a_plot_in_the_apps_look(qapp):
    plot = make_plot_item(TimeAxisItem(orientation="bottom"))
    assert plot.getAxis("left").fixedWidth == Y_AXIS_WIDTH
    assert not plot.getViewBox().state["mouseEnabled"][0] and plot.getViewBox().state["autoRange"] == [False, False]
    assert lane_grid(plot) is None


def test_a_stacked_plot_names_its_lanes(qapp):
    plot = make_plot_item(TimeAxisItem(orientation="bottom"), lanes=["dev:DATA:a", "dev:DATA:b", "dev:DATA:c"])
    assert plot.getAxis("left").fixedWidth == STACKED_AXIS_WIDTH
    assert sorted(plot.getAxis("left")._tickLevels[0]) == [(0.5, "c"), (1.5, "b"), (2.5, "a")]  # the first on top
    assert plot.getViewBox().viewRange()[1] == pytest.approx([0, 3])
    assert lane_grid(plot).lanes == 3


def test_a_lane_transform_puts_a_range_into_its_lane():
    transform = lane_transform(0, 3, -10.0, 10.0)  # the top lane of three: y 2..3
    low, high = transform.map(QPointF(0, -10.0)).y(), transform.map(QPointF(0, 10.0)).y()
    assert high - low == pytest.approx(LANE_FILL)
    assert 2.0 < low < high < 3.0


def test_corner_labels_name_left_value_right(qtbot):
    widget = pg.GraphicsLayoutWidget()
    qtbot.addWidget(widget)
    widget.resize(400, 200)
    plot = widget.addPlot()
    labels = corner_labels(plot.getViewBox(), "pleth   Berry · PPG", "#ff0000")
    labels[1].setText("97 %")
    widget.show()
    place_corner_labels(labels)
    assert labels[0].text() == "pleth   Berry · PPG" and labels[0].pos().x() == 6
    assert labels[1].pos().x() > labels[0].pos().x() and labels[1].brush().color() == QColor("#ff0000")


def test_a_marker_line_is_dashed_in_the_accent_colour(qapp):
    line = marker_line(12.5, "3")
    assert line.value() == 12.5 and line.label.format == "3"
    assert line.pen.color() == QColor(theme.TOKENS.accent)
