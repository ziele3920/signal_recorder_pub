"""What every signal plot of the apps is made of: the look, the calm Y range, the light time grid,
shaded spans, lanes for stacked channels and the colours per device.

The recorder's live plots (``src/gui/widgets/signal_plot_panel.py``) and the viewer's plots build
on these, so both draw signals the same way. Signals are keyed ``device:stream:signal``; a
stream is ``device:stream``.
"""
from __future__ import annotations

from datetime import datetime
import math
from typing import Callable

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QFont, QPen, QTransform
from PyQt6.QtWidgets import QGraphicsItem, QGraphicsRectItem, QGraphicsSimpleTextItem, QGraphicsWidget, QSizePolicy

from src.ui_common import theme

GRID_COLOR = theme.TOKENS.border
# One colour family per device (hue), its channels in lighter and darker shades; away from the
# accent blue, which marks the markers.
DEVICE_HUES = (180, 18, 140, 46, 280, 330)
CHANNEL_LIGHTNESS = (168, 140, 196, 120)
# The Y axis' width, the same on every plot so that times line up down a column.
Y_AXIS_WIDTH = 52
# Shading: missing data (or a stalled stream), a pause.
GAP_COLOR = QColor(theme.TOKENS.muted)
GAP_COLOR.setAlpha(34)
PAUSE_COLOR = QColor(theme.TOKENS.warn)
PAUSE_COLOR.setAlpha(26)
# A stream sending slower than it should (fainter than a pause).
SLOW_COLOR = QColor(theme.TOKENS.warn)
SLOW_COLOR.setAlpha(12)

# Y scaling of a stream's plots.
Y_AUTO, Y_SYMMETRIC, Y_FIXED = "auto", "symmetric", "fixed"
Y_MODE_TEXT = {Y_AUTO: "Auto", Y_SYMMETRIC: "Symmetric around zero", Y_FIXED: "Fixed at the current range"}

# Views: a plot per signal in columns, or a plot per stream with its channels stacked in lanes.
VIEW_GRID, VIEW_STACKED = "grid", "stacked"
# Stacked: a lane's height on screen (px), how much of its lane a channel's range uses, the
# width for the channel names on the left (longer names are cut).
LANE_MIN_PX, LANE_MAX_PX = 22, 80
LANE_FILL = 0.86
STACKED_AXIS_WIDTH = 112
LANE_NAME_CHARS = 16


def stream_of(key: str) -> str:
    """``device:stream`` of a signal key ``device:stream:signal`` (or of a stream id itself)."""
    return ":".join(key.split(":", 2)[:2])


def lane_name(key: str) -> str:
    """A signal's name for its lane, cut to ``LANE_NAME_CHARS``."""
    name = key.split(":", 2)[-1]
    return name if len(name) <= LANE_NAME_CHARS else name[:LANE_NAME_CHARS - 1] + "…"


def signal_color(device_index: int, channel_index: int) -> str:
    """The colour of a device's channel: the device's hue, the channel's shade of it."""
    hue = DEVICE_HUES[device_index % len(DEVICE_HUES)]
    lightness = CHANNEL_LIGHTNESS[channel_index % len(CHANNEL_LIGHTNESS)]
    return QColor.fromHsl(hue, 190, lightness).name()


def nice_step(span: float) -> float:
    """A 1/2/5 × 10^k step that divides ``span`` into at most about 10 parts."""
    if not span > 0:
        return 1.0
    step = 10 ** math.floor(math.log10(span / 10))
    for factor in (1, 2, 5, 10):
        if span / (step * factor) <= 10:
            return step * factor
    return step * 10


def nice_bounds(low: float, high: float) -> tuple[float, float]:
    """``(low, high)`` widened to multiples of a tidy step."""
    step = nice_step(high - low)
    return math.floor(low / step) * step, math.ceil(high / step) * step


def visible_extent(times: np.ndarray, values: np.ndarray, left: float, right: float):
    """The lowest and highest finite value between ``left`` and ``right`` (times sorted), or (None, None)."""
    start, end = np.searchsorted(times, (left, right))
    shown = values[start:end]
    finite = shown[np.isfinite(shown)] if len(shown) else shown
    if not len(finite):
        return None, None
    return float(finite.min()), float(finite.max())


class YScaler:
    """The Y range of one plot: it grows at once, shrinks slowly, and uses tidy values.

    Modes: ``Y_AUTO`` (the visible data), ``Y_SYMMETRIC`` (around zero) and
    ``Y_FIXED`` (``fixed`` stays). ``update()`` returns the new range when it
    changed noticeably, else None, so axes are not rebuilt for nothing.
    """

    HEADROOM = 0.08  # of the data's span, above and below
    SHRINK = 0.2  # of the way to a smaller range, per frame
    SHRINK_WHEN = 1.6  # shrink once the range is this many times the data's

    def __init__(self) -> None:
        self.range: tuple[float, float] | None = None
        self.mode = Y_AUTO
        self.fixed: tuple[float, float] | None = None
        self._shrinking = False  # gliding to a smaller range, until it gets there

    def set_mode(self, mode: str, fixed: tuple[float, float] | None = None) -> None:
        self.mode = mode
        self.fixed = fixed if mode == Y_FIXED else None
        if mode != Y_FIXED:
            self.range = None  # rescale from the data

    def update(self, low: float | None, high: float | None) -> tuple[float, float] | None:
        if self.mode == Y_FIXED and self.fixed is not None:
            if self.range == self.fixed:
                return None
            self.range = self.fixed
            return self.range
        if low is None or high is None:
            return None
        if self.mode == Y_SYMMETRIC:
            extent = max(abs(low), abs(high))
            low, high = -extent, extent
        span = high - low
        if not span > 0:
            span = max(abs(high) * 0.1, 1e-6)
            low, high = low - span / 2, high + span / 2
        target = nice_bounds(low - span * self.HEADROOM, high + span * self.HEADROOM)
        if self.mode == Y_SYMMETRIC:
            extent = max(abs(target[0]), abs(target[1]))
            target = (-extent, extent)
        if self.range is None:
            new = target
        else:
            current_low, current_high = self.range
            if low < current_low or high > current_high:  # the data left the range: grow now
                new = (min(current_low, target[0]), max(current_high, target[1]))
                self._shrinking = False
            elif self._shrinking or current_high - current_low > self.SHRINK_WHEN * (target[1] - target[0]):
                self._shrinking = True
                new = (current_low + (target[0] - current_low) * self.SHRINK,
                       current_high + (target[1] - current_high) * self.SHRINK)
                if abs(new[0] - target[0]) + abs(new[1] - target[1]) < 0.02 * (target[1] - target[0]):
                    new = target  # close enough: settle on the tidy range
                    self._shrinking = False
            else:
                return None
        if self.range is not None:
            current_span = self.range[1] - self.range[0]
            if abs(new[0] - self.range[0]) + abs(new[1] - self.range[1]) < 0.002 * current_span:
                return None
        self.range = new
        return new


def clock_label(value: float) -> str:
    """A wall-clock time (unix seconds) as ``HH:MM:SS``."""
    return datetime.fromtimestamp(value).strftime("%H:%M:%S")


class TimeAxisItem(pg.AxisItem):
    """A time axis; ``formatter`` turns a tick's value into its label (default: the clock time)."""

    def __init__(self, *args, formatter: Callable[[float], str] = clock_label, **kwargs):
        super().__init__(*args, **kwargs)
        self.formatter = formatter

    def tickStrings(self, values, scale, spacing):
        labels: list[str] = []
        for value in values:
            try:
                labels.append(self.formatter(float(value)))
            except (OverflowError, OSError, ValueError):
                labels.append("")
        return labels


class TimeGridItem(pg.GraphicsObject):
    """A light grid: a few vertical lines at whole seconds across a plot (cheaper than pyqtgraph's)."""

    def __init__(self, color: str = GRID_COLOR):
        super().__init__()
        self._pen = QPen(QColor(color))
        self._pen.setCosmetic(True)
        self._pen.setWidth(1)
        self.setZValue(-100)  # under the curves

    def boundingRect(self) -> QRectF:
        view = self.getViewBox()
        return view.viewRect() if view is not None else QRectF()

    def viewRangeChanged(self) -> None:  # called by pyqtgraph when the view moves
        self.prepareGeometryChange()
        self.update()

    def lines(self) -> list[float]:
        rect = self.boundingRect()
        if rect.width() <= 0:
            return []
        step = nice_step(rect.width() / 0.6)  # about 5 lines across the window
        first = math.ceil(rect.left() / step) * step
        return list(np.arange(first, rect.right(), step))

    def paint(self, painter, *args) -> None:
        rect = self.boundingRect()
        painter.setPen(self._pen)
        for x in self.lines():
            painter.drawLine(pg.QtCore.QPointF(x, rect.top()), pg.QtCore.QPointF(x, rect.bottom()))


class LiveCurve(pg.PlotDataItem):
    """A curve that does not work out what to draw while it is hidden (a stacked lane off screen):
    pyqtgraph does it for every curve each time the time range moves. It gets new data when
    shown again."""

    def viewRangeChanged(self, vb=None, ranges=None, changed=None):
        if self.isVisible():
            super().viewRangeChanged(vb, ranges, changed)


class LaneGridItem(pg.GraphicsObject):
    """The borders between a stacked plot's lanes: a faint horizontal line between channels."""

    def __init__(self, lanes: int, color: str = GRID_COLOR):
        super().__init__()
        self.lanes = lanes
        self._pen = QPen(QColor(color))
        self._pen.setCosmetic(True)
        self._pen.setWidth(1)
        self.setZValue(-100)

    def boundingRect(self) -> QRectF:
        view = self.getViewBox()
        return view.viewRect() if view is not None else QRectF()

    def viewRangeChanged(self) -> None:
        self.prepareGeometryChange()
        self.update()

    def paint(self, painter, *args) -> None:
        rect = self.boundingRect()
        painter.setPen(self._pen)
        for y in range(1, self.lanes):
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))


class ShadeItem(pg.GraphicsObject):
    """Shaded time spans across a plot: missing data, a stalled stream, a pause.

    ``set_spans([(start, end, QColor)])`` in the plot's time domain; hidden (not
    painted at all) while there is nothing to shade.
    """

    def __init__(self):
        super().__init__()
        self._spans: list = []
        self.setZValue(-90)  # over the grid, under the curves
        self.hide()

    def set_spans(self, spans: list) -> None:
        if spans != self._spans:
            self._spans = spans
            self.setVisible(bool(spans))
            self.update()

    def spans(self) -> list:
        return list(self._spans)

    def boundingRect(self) -> QRectF:
        view = self.getViewBox()
        return view.viewRect() if view is not None else QRectF()

    def viewRangeChanged(self) -> None:
        self.prepareGeometryChange()

    def paint(self, painter, *args) -> None:
        rect = self.boundingRect()
        painter.setPen(Qt.PenStyle.NoPen)
        for start, end, color in self._spans:
            left, right = max(start, rect.left()), min(end, rect.right())
            if right > left:
                painter.setBrush(QBrush(color))
                painter.drawRect(QRectF(left, rect.top(), right - left, rect.height()))


class PlotSlot(QGraphicsWidget):
    """A plot's place in the grid until the plot is made (it is made when it comes on screen)."""

    def __init__(self, height: int):
        super().__init__()
        self.setMinimumHeight(height)
        self.setMaximumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)


def make_plot_item(time_axis: pg.AxisItem, lanes: list[str] | None = None) -> pg.PlotItem:
    """An empty plot in the apps' look: no menu, buttons or mouse zoom, axes in the theme's colours,
    ranges left to the caller. ``lanes``: a stacked plot's signals, top first (each named on the
    left; channel i takes y from lanes-1-i to lanes-i)."""
    plot_item = pg.PlotItem(axisItems={"bottom": time_axis})
    plot_item.setMenuEnabled(False)
    plot_item.setMouseEnabled(x=False, y=False)
    plot_item.hideButtons()
    plot_item.setLabel("left", "")
    tokens = theme.TOKENS
    for axis_name in ("left", "bottom"):
        axis = plot_item.getAxis(axis_name)
        axis.enableAutoSIPrefix(False)
        axis.setPen(pg.mkPen(tokens.border_strong))
        axis.setTextPen(pg.mkPen(tokens.muted))
        axis.setStyle(tickFont=theme.plot_font(), tickLength=-4)
    left_axis = plot_item.getAxis("left")
    left_axis.setWidth(STACKED_AXIS_WIDTH if lanes is not None else Y_AXIS_WIDTH)
    if lanes is not None:
        count = len(lanes)
        left_axis.setTicks([[(count - 1 - i + 0.5, lane_name(s)) for i, s in enumerate(lanes)], []])
        left_axis.setStyle(tickLength=0)

    view_box = plot_item.getViewBox()
    view_box.setMenuEnabled(False)
    view_box.setMouseEnabled(x=False, y=False)
    view_box.disableAutoRange()
    if lanes is not None:
        plot_item.setYRange(0, len(lanes), padding=0.0)
        plot_item.addItem(LaneGridItem(len(lanes)), ignoreBounds=True)
    return plot_item


def lane_grid(plot_item: pg.PlotItem) -> LaneGridItem | None:
    """A stacked plot's lane borders (made by ``make_plot_item``), or None."""
    return next((item for item in plot_item.items if isinstance(item, LaneGridItem)), None)


def lane_transform(index: int, lanes: int, low: float, high: float) -> QTransform:
    """Scales and moves a curve whose range is ``low``..``high`` into lane ``index`` (top first)."""
    scale = LANE_FILL / (high - low)
    bottom = lanes - 1 - index + (1 - LANE_FILL) / 2
    return QTransform(1, 0, 0, scale, 0, bottom - low * scale)


def corner_labels(view_box, title: str, value_color: str) -> tuple[QGraphicsSimpleTextItem, QGraphicsSimpleTextItem]:
    """A plot's name (top left, muted) and value (top right, bold in ``value_color``), each on a faint
    backing so they stay readable over the curve; place them with ``place_corner_labels``."""
    name = QGraphicsSimpleTextItem(title, view_box)
    name.setBrush(QBrush(QColor(theme.TOKENS.muted)))
    font = theme.plot_font()
    name.setFont(font)
    value = QGraphicsSimpleTextItem("", view_box)
    bold = QFont(font)
    bold.setBold(True)
    value.setFont(bold)
    value.setBrush(QBrush(pg.mkColor(value_color)))
    backing = QColor(theme.TOKENS.input)
    backing.setAlpha(200)
    for item in (name, value):
        item.setZValue(1000)
        # Painted from a pixmap, made again only when its text changes.
        item.setCacheMode(QGraphicsItem.CacheMode.DeviceCoordinateCache)
        box = QGraphicsRectItem(item)
        box.setFlag(QGraphicsItem.GraphicsItemFlag.ItemStacksBehindParent)
        box.setPen(QPen(Qt.PenStyle.NoPen))
        box.setBrush(QBrush(backing))
    return name, value


def place_corner_labels(labels: tuple[QGraphicsSimpleTextItem, QGraphicsSimpleTextItem]) -> None:
    """The name at the top left, the value at the top right of their view box."""
    view_box = labels[0].parentItem()
    width = view_box.boundingRect().width()
    labels[0].setPos(6, 3)
    labels[1].setPos(max(6, width - labels[1].boundingRect().width() - 6), 3)
    for label in labels:
        box = label.childItems()[0]
        box.setRect(label.boundingRect().adjusted(-3, 0, 3, 0) if label.text() else QRectF())


def marker_line(stamp: float, label: str) -> pg.InfiniteLine:
    """A marker: a dashed vertical line in the accent colour, its label near the top."""
    accent = theme.TOKENS.accent
    pen = pg.mkPen(color=accent, style=Qt.PenStyle.DashLine, width=1.2)
    return pg.InfiniteLine(pos=stamp, angle=90, pen=pen, label=label,
                           labelOpts={"color": accent, "position": 0.86, "anchors": [(0, 0), (0, 0)],
                                      "fill": pg.mkBrush(theme.TOKENS.surface)})


def system_line(stamp: float, label: str) -> pg.InfiniteLine:
    """Something the recorder noticed (a reconnect, the experiment's start): a thin muted line."""
    muted = theme.TOKENS.muted
    return pg.InfiniteLine(pos=stamp, angle=90, pen=pg.mkPen(color=muted, width=1), label=label,
                           labelOpts={"color": muted, "position": 0.08, "anchors": [(0, 1), (0, 1)],
                                      "fill": pg.mkBrush(theme.TOKENS.surface)})


def hover_line() -> pg.InfiniteLine:
    """The line at the time under the mouse."""
    line = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen(theme.TOKENS.muted, width=1))
    line.setZValue(500)
    return line
