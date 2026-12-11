"""The plots of an open recording, drawn like the recorder's live plots.

One plot per ticked signal in 1-4 columns (``VIEW_GRID``), or one plot per
stream with its ticked channels in lanes (``VIEW_STACKED``), all showing the
same time window (``set_window``). The time axis counts from the session's
start (``ElapsedAxisItem``). Plots are made when they come into view (light
``PlotSlot`` placeholders before), curves are drawn at screen resolution (peak
downsampling, clipped to the view) and break where a stream has a gap (no
sample for ``GAP_PERIODS`` sample periods, at least ``GAP_MIN_S``), which is
shaded. Each plot's Y range fits the samples in the window (auto, symmetric
around zero or fixed, per stream; tidy values with headroom).

The mouse wheel zooms the time window around the pointer and dragging moves
it; every plot follows and ``window_changed`` tells the session window. The
hover readout shows the time under the pointer and each plot's value there.

Events (``set_events``) are drawn in the groups shown (``set_event_groups``:
markers, notes, the recorder's own): markers and notes as dashed accent lines
like the recorder's, the recorder's events as thin muted lines (those with a
label), pauses shaded amber on every plot, a stalled or slow stream shaded on
its own plots. Lines exist only for the events inside the window. The hover
readout names the event under the pointer.
"""
from __future__ import annotations

from datetime import datetime
import math
from typing import Iterable

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QTimer, pyqtSignal
from PyQt6.QtWidgets import QAbstractScrollArea, QGraphicsWidget, QVBoxLayout, QWidget

from src.recording_io import MARKER, NOTE, PAUSE, SLOW, SYSTEM, Event, Span, StreamData
from src.ui_common import theme
from src.ui_common.plots import (
    GAP_COLOR, LANE_MAX_PX, LANE_MIN_PX, PAUSE_COLOR, SLOW_COLOR, VIEW_GRID, VIEW_STACKED, Y_AUTO, Y_FIXED, PlotSlot,
    ShadeItem, TimeGridItem, YScaler, corner_labels, hover_line, lane_name, lane_transform, make_plot_item,
    marker_line, place_corner_labels, signal_color, stream_of, system_line, visible_extent,
)
from src.viewer.time_axis import ElapsedAxisItem, format_elapsed

# A gap: no sample for this many sample periods (at least GAP_MIN_S).
GAP_PERIODS = 5
GAP_MIN_S = 0.5
# Plot heights in the grid by columns (lower when four rows would not fit), and the least.
PLOT_HEIGHTS = {1: 320, 2: 220, 3: 180, 4: 150}
MIN_PLOT_HEIGHT = 110
SPACING = 8
# The narrowest window the mouse can zoom to (s).
MIN_WINDOW_S = 0.05
# A hovered value counts if a sample is this many sample periods from the pointer (else "–").
HOVER_PERIODS = 3
# The event under the pointer: this close to its line (px).
EVENT_HOVER_PX = 5
# Every event group, all shown at first.
EVENT_GROUPS = (MARKER, NOTE, SYSTEM)


def drawn_as_line(event: Event) -> bool:
    """Markers and notes always; the recorder's own only with a label (span boundaries are shaded)."""
    return event.category in (MARKER, NOTE) or bool(event.label)


def span_color(span: Span):
    return PAUSE_COLOR if span.kind == PAUSE else SLOW_COLOR if span.kind == SLOW else GAP_COLOR


def find_gaps(times: np.ndarray) -> np.ndarray:
    """Indexes ``i`` where the step from sample ``i`` to ``i + 1`` is a gap."""
    if len(times) < 3:
        return np.empty(0, dtype=int)
    diffs = np.diff(times)
    period = float(np.median(diffs))
    threshold = max(GAP_PERIODS * period, GAP_MIN_S)
    return np.nonzero(diffs > threshold)[0]


def with_breaks(data: StreamData) -> tuple[np.ndarray, np.ndarray, list[tuple[float, float]]]:
    """The stream's times and values with a NaN row in each gap (curves break there), and the gaps."""
    times, values = data.times, data.values
    at = find_gaps(times)
    spans = [(float(times[i]), float(times[i + 1])) for i in at]
    if len(at):
        times = np.insert(times, at + 1, times[at] + 1e-6)
        values = np.insert(values, at + 1, np.nan, axis=0)
    return times, values, spans


class ReviewPlotPanel(QWidget):
    window_changed = pyqtSignal(float, float)  # moved or zoomed with the mouse

    _PEN_WIDTH = 1

    def __init__(self, parent=None):
        super().__init__(parent)
        self._start = 0.0  # zero of the time axis (the session's start)
        self._unix_offset: float | None = None
        self._limits = (0.0, 1.0)  # how far the window can go
        self._window = (0.0, 30.0)
        self._order: list[str] = []  # every signal of the session, in order (colours, layout)
        self._units: dict[str, str] = {}
        self._data: dict[str, tuple[np.ndarray, np.ndarray]] = {}  # stream -> times, values (with breaks)
        self._columns_of: dict[str, int] = {}  # signal -> its column in its stream's values
        self._gaps: dict[str, list[tuple[float, float]]] = {}
        self._periods: dict[str, float] = {}
        self._selected: list[str] = []
        self._view = VIEW_GRID
        self._columns = 2
        self._grid = True
        self._y_modes: dict[str, str] = {}
        self._fixed: dict[str, tuple[float, float]] = {}  # signal -> its range when fixed
        self._events: list[Event] = []
        self._event_times = np.empty(0)
        self._spans: list[Span] = []
        self._event_groups: set[str] = set(EVENT_GROUPS)
        self._event_lines: dict[str, dict[int, pg.InfiniteLine]] = {}  # plot -> event index -> its line

        self._plots: dict[str, pg.PlotItem] = {}
        self._curves: dict[str, pg.PlotDataItem] = {}
        self._labels: dict[str, tuple] = {}
        self._shades: dict[str, ShadeItem] = {}
        self._grids: dict[str, TimeGridItem] = {}
        self._hover_lines: dict[str, pg.InfiniteLine] = {}
        self._layout_keys: list[str] = []
        self._plot_signals: dict[str, list[str]] = {}
        self._slots: dict[str, QGraphicsWidget] = {}
        self._slot_places: dict[str, tuple[int, int, bool]] = {}
        self._slot_heights: dict[str, int] = {}
        self._applying = False  # setting ranges ourselves: not the mouse
        self._hover_pos: QPointF | None = None
        self._scroll_area: QAbstractScrollArea | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.empty_label = theme.label("No signals ticked. Tick signals on the left to plot them.", "muted")
        layout.addWidget(self.empty_label)
        self._figure = pg.GraphicsLayoutWidget()
        self._figure.setBackground(theme.TOKENS.surface)
        self._figure.setFont(theme.plot_font())
        self._figure.ci.layout.setVerticalSpacing(SPACING)
        self._figure.scene().sigMouseMoved.connect(self._on_mouse_moved)
        self._figure.viewport().installEventFilter(self)
        layout.addWidget(self._figure, stretch=1)

        # Plots coming into view are made after the scroll or resize settles (one pass per burst).
        self._make_timer = QTimer(self)
        self._make_timer.setSingleShot(True)
        self._make_timer.setInterval(0)
        self._make_timer.timeout.connect(self._make_visible_plots)

    # ── the session ──────────────────────────────────────────────────────

    def set_session(self, start: float, limits: tuple[float, float], signal_keys: Iterable[str],
                    units: dict[str, str] | None = None, unix_offset: float | None = None) -> None:
        self._start = float(start)
        low, high = limits
        self._limits = (float(low), float(max(high, low + MIN_WINDOW_S)))
        self._order = list(signal_keys)
        self._units = {key: unit for key, unit in (units or {}).items() if unit}
        self._unix_offset = unix_offset
        self._relayout()

    def set_stream_data(self, stream_id: str, data: StreamData, signal_keys: list[str]) -> None:
        """A stream's samples (``signal_keys``: its channels, in the values' column order)."""
        times, values, gaps = with_breaks(data)
        self._data[stream_id] = (times, values)
        self._gaps[stream_id] = gaps
        diffs = np.diff(data.times[: 2000])
        self._periods[stream_id] = float(np.median(diffs)) if len(diffs) else 0.0
        for column, key in enumerate(signal_keys):
            self._columns_of[key] = column
        for key in signal_keys:
            if key in self._curves:
                self._fill_curve(key)
        for plot_key in self._plots:
            if stream_of(plot_key) == stream_id:
                self._shades[plot_key].set_spans(self._shade_spans(plot_key))
                self._fit_y(plot_key)
                self._show_value(plot_key, "")

    def has_data(self, stream_id: str) -> bool:
        return stream_id in self._data

    def gaps(self, stream_id: str) -> list[tuple[float, float]]:
        return list(self._gaps.get(stream_id, []))

    # ── what is shown ────────────────────────────────────────────────────

    def set_selected_signals(self, keys: Iterable[str]) -> None:
        wanted = set(keys)
        self._selected = [key for key in self._order if key in wanted]
        self._relayout()

    def selected_signals(self) -> list[str]:
        return list(self._selected)

    @property
    def view(self) -> str:
        return self._view

    def set_view(self, view: str) -> None:
        view = VIEW_STACKED if view == VIEW_STACKED else VIEW_GRID
        if view != self._view:
            self._view = view
            self._forget_plots()
            self._relayout()

    def set_columns(self, columns: int) -> None:
        columns = max(1, min(4, int(columns)))
        if columns != self._columns:
            self._columns = columns
            self._relayout()

    def set_grid(self, shown: bool) -> None:
        self._grid = bool(shown)
        for grid in self._grids.values():
            grid.setVisible(self._grid)

    def set_y_mode(self, stream_id: str, mode: str) -> None:
        """Auto, symmetric around zero, or fixed at the range shown now (per stream)."""
        self._y_modes[stream_id] = mode
        for key in self._order:
            if stream_of(key) != stream_id:
                continue
            if mode == Y_FIXED:
                self._fixed[key] = self._target_range(key, Y_AUTO) or (-1.0, 1.0)
            else:
                self._fixed.pop(key, None)
        for plot_key in self._plots:
            if stream_of(plot_key) == stream_id:
                self._fit_y(plot_key)

    def y_mode(self, stream_id: str) -> str:
        return self._y_modes.get(stream_id, Y_AUTO)

    # ── the time window ─────────────────────────────────────────────────

    def window(self) -> tuple[float, float]:
        return self._window

    def limits(self) -> tuple[float, float]:
        return self._limits

    def set_window(self, left: float, right: float) -> None:
        """Show ``left``..``right`` (session clock) on every plot."""
        self._window = (float(left), float(right))
        self._applying = True
        try:
            for plot in self._plots.values():
                plot.setXRange(left, right, padding=0.0)
        finally:
            self._applying = False
        self._update_event_lines()
        self._fit_y_all()  # now, so the plots are painted once per change

    def _on_manual_range(self, plot_key: str) -> None:
        """The mouse moved or zoomed a plot: every plot follows."""
        if self._applying or plot_key not in self._plots:
            return
        left, right = self._plots[plot_key].getViewBox().viewRange()[0]
        self.set_window(left, right)
        self.window_changed.emit(left, right)

    # ── layout ──────────────────────────────────────────────────────────

    def _forget_plots(self) -> None:
        for store in (self._plots, self._curves, self._labels, self._shades, self._grids, self._hover_lines,
                      self._event_lines):
            store.clear()
        self._figure.clear()

    def _relayout(self) -> None:
        self._figure.clear()
        self._slots.clear()
        self._slot_places.clear()
        self._slot_heights.clear()
        self.empty_label.setVisible(not self._selected)
        if self._view == VIEW_STACKED:
            groups: dict[str, list[str]] = {}
            for key in self._selected:
                groups.setdefault(stream_of(key), []).append(key)
            for stream_id in list(self._plots):
                if groups.get(stream_id) != self._plot_signals.get(stream_id):
                    self._drop_plot(stream_id)  # other lanes now: made again
            self._plot_signals = groups
            self._layout_keys = list(groups)
            self._place_stacked()
        else:
            for key in list(self._plots):
                if key not in self._selected:
                    self._drop_plot(key)
            self._plot_signals = {key: [key] for key in self._selected}
            self._layout_keys = list(self._selected)
            self._place_grid()
        self._make_timer.start()

    def _drop_plot(self, plot_key: str) -> None:
        self._plots.pop(plot_key, None)
        for signal in self._plot_signals.get(plot_key, [plot_key]):
            self._curves.pop(signal, None)
        for store in (self._labels, self._shades, self._grids, self._hover_lines, self._event_lines):
            store.pop(plot_key, None)

    def _viewport_height(self) -> int:
        area = self._find_scroll_area()
        return area.viewport().height() if area is not None else max(self.height(), 0)

    def _place_grid(self) -> None:
        keys = self._layout_keys
        height = PLOT_HEIGHTS.get(self._columns, 180)
        viewport = self._viewport_height()
        if viewport > 0 and self._columns <= 2:  # four rows fit without scrolling
            height = min(height, max(MIN_PLOT_HEIGHT, (viewport - 3 * SPACING - 8) // 4))
        rows = (len(keys) + self._columns - 1) // self._columns
        for index, key in enumerate(keys):
            row, column = divmod(index, self._columns)
            column_rows = len(range(column, len(keys), self._columns))
            self._place(key, row, column, row == column_rows - 1, height)
        total = rows * height + max(0, rows - 1) * SPACING + 8 if rows else 0
        self._figure.setMinimumHeight(total)
        self.setMinimumHeight(total)

    def _place_stacked(self) -> None:
        axis_px, padding = 26, 10
        count = len(self._layout_keys)
        lanes = sum(len(signals) for signals in self._plot_signals.values())
        room = (self._viewport_height() or 600) - 8 - axis_px - count * padding - max(0, count - 1) * SPACING
        lane_px = int(min(LANE_MAX_PX, max(LANE_MIN_PX, room / lanes))) if lanes else LANE_MIN_PX
        total = 8
        for row, stream_id in enumerate(self._layout_keys):
            bottom = row == count - 1
            height = len(self._plot_signals[stream_id]) * lane_px + padding + (axis_px if bottom else 0)
            self._place(stream_id, row, 0, bottom, height)
            total += height + SPACING
        self._figure.setMinimumHeight(total if count else 0)
        self.setMinimumHeight(total if count else 0)

    def _place(self, key: str, row: int, column: int, bottom: bool, height: int) -> None:
        self._slot_places[key] = (row, column, bottom)
        self._slot_heights[key] = height
        item = self._plots.get(key) or PlotSlot(height)
        item.setMinimumHeight(height)
        item.setMaximumHeight(height)
        self._figure.addItem(item, row=row, col=column)
        self._slots[key] = item
        if isinstance(item, pg.PlotItem):
            self._show_time_labels(item, bottom)

    @staticmethod
    def _show_time_labels(plot: pg.PlotItem, shown: bool) -> None:
        """Time labels only under the last plot of each column (all show the same window)."""
        plot.showAxis("bottom", shown)
        plot.getAxis("bottom").setStyle(showValues=shown)

    def _find_scroll_area(self) -> QAbstractScrollArea | None:
        if self._scroll_area is None:
            widget = self.parentWidget()
            while widget is not None and not isinstance(widget, QAbstractScrollArea):
                widget = widget.parentWidget()
            self._scroll_area = widget
            if widget is not None:
                widget.verticalScrollBar().valueChanged.connect(lambda _value: self._make_timer.start())
                widget.viewport().installEventFilter(self)
        return self._scroll_area

    def _shown_rect(self) -> QRect:
        rect = self._figure.rect()
        area = self._find_scroll_area()
        if area is None:
            return rect
        top_left = self._figure.mapFrom(area.viewport(), QPoint(0, 0))
        return rect.intersected(QRect(top_left, area.viewport().size()))

    def visible_keys(self) -> list[str]:
        """The plots on screen."""
        if not self.isVisible() or not self._layout_keys:
            return []
        region = self._shown_rect()
        if region.isEmpty():
            return []
        return [key for key in self._layout_keys
                if self._figure.mapFromScene(self._slots[key].sceneBoundingRect()).boundingRect().intersects(region)]

    def _make_visible_plots(self) -> None:
        for key in self.visible_keys():
            if self._slots.get(key) is not self._plots.get(key):
                self._make_plot(key)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._find_scroll_area()
        self._make_timer.start()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._make_timer.start()

    # ── making a plot ───────────────────────────────────────────────────

    def _make_plot(self, key: str) -> None:
        if key not in self._plots:
            self._plots[key] = self._new_plot(key)
        plot = self._plots[key]
        slot = self._slots.get(key)
        if slot is not None and slot is not plot:
            self._figure.ci.removeItem(slot)
        row, column, bottom = self._slot_places[key]
        self._place(key, row, column, bottom, self._slot_heights[key])
        self._applying = True
        try:
            plot.setXRange(*self._window, padding=0.0)
        finally:
            self._applying = False
        self._update_event_lines([key])
        self._fit_y(key)

    def _new_plot(self, key: str) -> pg.PlotItem:
        signals = self._plot_signals.get(key, [key])
        stacked = self._view == VIEW_STACKED
        plot = make_plot_item(ElapsedAxisItem(self._start, orientation="bottom"), lanes=signals if stacked else None)
        view_box = plot.getViewBox()
        view_box.setMouseEnabled(x=True, y=False)  # wheel zooms, drag moves the window
        low, high = self._limits
        view_box.setLimits(xMin=low, xMax=high, minXRange=MIN_WINDOW_S)
        view_box.sigRangeChangedManually.connect(lambda *_args, key=key: self._on_manual_range(key))

        shade = ShadeItem()
        plot.addItem(shade, ignoreBounds=True)
        self._shades[key] = shade
        grid = TimeGridItem()
        grid.setVisible(self._grid)
        plot.addItem(grid, ignoreBounds=True)
        self._grids[key] = grid

        device, stream, signal = (key.split(":", 2) + ["", ""])[:3]
        title = f"{signal}   {device} · {stream}" if signal else f"{device} · {stream}"
        labels = corner_labels(view_box, title, theme.TOKENS.text if stacked else self._color(key))
        self._labels[key] = labels
        view_box.sigResized.connect(lambda _view, labels=labels: place_corner_labels(labels))
        place_corner_labels(labels)

        for signal_key in signals:
            curve = pg.PlotDataItem([], [], pen=pg.mkPen(self._color(signal_key), width=self._PEN_WIDTH),
                                    connect="finite")
            plot.addItem(curve)  # first: adding applies the plot's own downsampling and clipping
            curve.setClipToView(True)
            curve.setDownsampling(auto=True, method="peak")  # about two points per pixel column
            self._curves[signal_key] = curve
            self._fill_curve(signal_key)
        shade.set_spans(self._shade_spans(key))
        if not self._data.get(stream_of(key)):
            labels[1].setText("reading…")
            place_corner_labels(labels)
        return plot

    def _fill_curve(self, key: str) -> None:
        stream = self._data.get(stream_of(key))
        column = self._columns_of.get(key)
        if stream is None or column is None:
            return
        times, values = stream
        self._curves[key].setData(times, values[:, column])

    def _shade_spans(self, plot_key: str) -> list:
        """Its stream's gaps, and (recorder events shown) the pauses and its stream's stalls and slow rates."""
        stream_id = stream_of(plot_key)
        spans = [(start, end, GAP_COLOR) for start, end in self._gaps.get(stream_id, [])]
        if SYSTEM in self._event_groups:
            spans += [(span.start, span.end, span_color(span)) for span in self._spans
                      if not span.source or span.source == stream_id]
        return spans

    # ── events ──────────────────────────────────────────────────────────

    def set_events(self, events: Iterable[Event], spans: Iterable[Span] = ()) -> None:
        self._events = sorted(events, key=lambda event: event.time)
        self._event_times = np.array([event.time for event in self._events])
        self._spans = list(spans)
        self._redraw_events()

    def set_event_groups(self, groups: Iterable[str]) -> None:
        """Which groups are drawn (MARKER, NOTE, SYSTEM); none: no events at all."""
        self._event_groups = set(groups)
        self._redraw_events()

    def event_groups(self) -> set[str]:
        return set(self._event_groups)

    def _redraw_events(self) -> None:
        for lines in self._event_lines.values():
            for line in lines.values():
                self._remove_line(line)
        self._event_lines.clear()
        self._update_event_lines()
        for key, shade in self._shades.items():
            shade.set_spans(self._shade_spans(key))

    def _events_in_window(self) -> list[int]:
        """Indexes of the events drawn as lines inside the window (in the groups shown)."""
        if not len(self._event_times):
            return []
        first, last = np.searchsorted(self._event_times, self._window)
        return [index for index in range(int(first), int(last) + 1) if index < len(self._events)
                and self._events[index].time <= self._window[1]
                and self._events[index].category in self._event_groups and drawn_as_line(self._events[index])]

    def _update_event_lines(self, keys: list[str] | None = None) -> None:
        """Lines for the events inside the window on the plots made, none for those outside."""
        wanted = self._events_in_window()
        for key in keys if keys is not None else list(self._plots):
            plot = self._plots.get(key)
            if plot is None:
                continue
            lines = self._event_lines.setdefault(key, {})
            for index in [i for i in lines if i not in wanted]:
                self._remove_line(lines.pop(index))
            for index in wanted:
                if index not in lines:
                    event = self._events[index]
                    line = marker_line(event.time, event.label) if event.category in (MARKER, NOTE) \
                        else system_line(event.time, event.label)
                    plot.addItem(line, ignoreBounds=True)
                    lines[index] = line

    @staticmethod
    def _remove_line(line: pg.InfiniteLine) -> None:
        view = line.getViewBox()
        if view is not None:
            view.removeItem(line)

    def event_line_count(self, key: str) -> int:
        return len(self._event_lines.get(key, {}))

    def event_at(self, key: str, at: float) -> Event | None:
        """The event drawn on plot ``key`` nearest to ``at``, if its line is within ``EVENT_HOVER_PX``."""
        plot = self._plots.get(key)
        lines = self._event_lines.get(key, {})
        if plot is None or not lines:
            return None
        pixel = plot.getViewBox().viewPixelSize()[0]
        index = min(lines, key=lambda i: abs(self._events[i].time - at))
        return self._events[index] if abs(self._events[index].time - at) <= EVENT_HOVER_PX * pixel else None

    def _color(self, key: str) -> str:
        """One colour family per device (its hue), its channels in shades of it; stable per signal."""
        devices: list[str] = []
        for other in self._order:
            name = other.split(":", 1)[0]
            if name not in devices:
                devices.append(name)
        device = key.split(":", 1)[0]
        siblings = [other for other in self._order if other.split(":", 1)[0] == device]
        return signal_color(devices.index(device) if device in devices else len(devices),
                            siblings.index(key) if key in siblings else 0)

    # ── Y ───────────────────────────────────────────────────────────────

    def _target_range(self, key: str, mode: str) -> tuple[float, float] | None:
        stream = self._data.get(stream_of(key))
        column = self._columns_of.get(key)
        if stream is None or column is None:
            return None
        low, high = visible_extent(stream[0], stream[1][:, column], *self._window)
        scaler = YScaler()
        scaler.set_mode(mode)
        return scaler.update(low, high)

    def _range_of(self, key: str) -> tuple[float, float] | None:
        mode = self.y_mode(stream_of(key))
        if mode == Y_FIXED and key in self._fixed:
            return self._fixed[key]
        return self._target_range(key, Y_AUTO if mode == Y_FIXED else mode)

    def _fit_y(self, plot_key: str) -> None:
        plot = self._plots.get(plot_key)
        if plot is None:
            return
        if self._view == VIEW_STACKED:
            signals = self._plot_signals.get(plot_key, [])
            for index, signal in enumerate(signals):
                y_range = self._range_of(signal)
                if y_range is not None and signal in self._curves:
                    self._curves[signal].setTransform(lane_transform(index, len(signals), *y_range))
        else:
            y_range = self._range_of(plot_key)
            if y_range is not None:
                plot.setYRange(*y_range, padding=0.0)

    def _fit_y_all(self) -> None:
        for key in self._plots:
            self._fit_y(key)
        self._update_hover()

    def lane_range(self, signal: str) -> tuple[float, float] | None:
        """Stacked: where a signal's Y range is drawn in its plot (lane units), or None."""
        curve = self._curves.get(signal)
        y_range = self._range_of(signal)
        if curve is None or y_range is None:
            return None
        transform = curve.transform()
        return transform.map(QPointF(0, y_range[0])).y(), transform.map(QPointF(0, y_range[1])).y()

    # ── hover readout ───────────────────────────────────────────────────

    def _on_mouse_moved(self, scene_pos) -> None:
        self._hover_pos = QPointF(scene_pos)
        if self.hovered_key() is None:
            self._hover_pos = None
        self._update_hover()

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Leave and watched is self._figure.viewport():
            self._hover_pos = None
            self._update_hover()
        elif event.type() == QEvent.Type.Resize and self._scroll_area is not None \
                and watched is self._scroll_area.viewport():
            self._relayout()  # plot heights follow the screen
        return super().eventFilter(watched, event)

    def hovered_key(self) -> str | None:
        if self._hover_pos is None:
            return None
        for key in self._layout_keys:
            plot = self._plots.get(key)
            if plot is not None and self._slots.get(key) is plot and \
                    plot.getViewBox().sceneBoundingRect().contains(self._hover_pos):
                return key
        return None

    def hover_time(self) -> float | None:
        key = self.hovered_key()
        if key is None:
            return None
        return float(self._plots[key].getViewBox().mapSceneToView(self._hover_pos).x())

    def hovered_lane(self) -> str | None:
        key = self.hovered_key()
        if key is None or self._view != VIEW_STACKED:
            return None
        signals = self._plot_signals.get(key, [])
        y = self._plots[key].getViewBox().mapSceneToView(self._hover_pos).y()
        index = len(signals) - 1 - math.floor(y)
        return signals[index] if 0 <= index < len(signals) else None

    def _update_hover(self) -> None:
        hovered, at = self.hovered_key(), self.hover_time()
        for key, plot in self._plots.items():
            if self._slots.get(key) is not plot:
                continue
            line = self._hover_lines.get(key)
            if at is None:
                if line is not None:
                    line.hide()
                if self._data.get(stream_of(key)):
                    self._show_value(key, "")
                continue
            if line is None:
                line = self._hover_lines[key] = hover_line()
                plot.addItem(line, ignoreBounds=True)
            line.setPos(at)
            line.show()
            if self._view == VIEW_STACKED:
                lane = self.hovered_lane() if key == hovered else None
                text = f"{lane_name(lane)}: {self.value_at(lane, at)}" if lane else ""
            else:
                text = self.value_at(key, at)
            if key == hovered:
                text = f"{self.time_text(at)}   {text}"
                event = self.event_at(key, at)
                if event is not None:
                    text += f"   · {event.describe()}"
            self._show_value(key, text)

    def time_text(self, at: float) -> str:
        """Time from the start under the pointer, and the time of day when known."""
        span = self._window[1] - self._window[0]
        text = format_elapsed(at - self._start, 0.01 if span < 10 else 0.1)
        if self._unix_offset is not None:
            text += f" ({datetime.fromtimestamp(at + self._unix_offset):%H:%M:%S})"
        return text

    def value_at(self, key: str, at: float) -> str:
        """A signal's sample nearest to ``at``, formatted ("–" if none is near)."""
        stream = self._data.get(stream_of(key))
        column = self._columns_of.get(key)
        if stream is None or column is None or not len(stream[0]):
            return "–"
        times = stream[0]
        index = int(np.clip(np.searchsorted(times, at), 0, len(times) - 1))
        if index > 0 and abs(times[index - 1] - at) < abs(times[index] - at):
            index -= 1
        near = max(HOVER_PERIODS * self._periods.get(stream_of(key), 0.0), 1e-3)
        value = float(stream[1][index, column])
        if abs(times[index] - at) > near or not math.isfinite(value):
            return "–"
        unit = self._units.get(key, "")
        return f"{value:.4g} {unit}".strip()

    def _show_value(self, key: str, text: str) -> None:
        labels = self._labels.get(key)
        if labels is not None and labels[1].text() != text:
            labels[1].setText(text)
            place_corner_labels(labels)

    def name_label(self, key: str) -> str:
        return self._labels[key][0].text() if key in self._labels else ""

    def value_label(self, key: str) -> str:
        return self._labels[key][1].text() if key in self._labels else ""

    def plot(self, key: str) -> pg.PlotItem | None:
        """A made plot (None while it is a placeholder)."""
        plot = self._plots.get(key)
        return plot if plot is not None and self._slots.get(key) is plot else None

    def curve(self, signal: str) -> pg.PlotDataItem | None:
        return self._curves.get(signal)
