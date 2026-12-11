"""Live preview plots: one plot per signal in a grid, scrolling on one clock.

Each frame (``frame_rate`` per second, 10 by default) the time window ends at
``now - DISPLAY_DELAY_S`` for every plot, so all plots show the same moment
and move smoothly even though samples arrive in batches. Only the plots on
screen are updated (``_visible_keys``): their curves get new data, the time
range and a calm Y range (``YScaler``); plots scrolled out of view catch up
when they come into view. Curves are drawn at screen resolution (peak
downsampling, clipped to the view). Each signal keeps only the samples it may
still show (``retention_seconds``), and marker lines exist only while their
marker is inside the window.

Samples are rebased to wall-clock time for display (``_stream_time_offset``);
the CSV files keep the original timestamps.

The plots are made of the parts the apps share (``src/ui_common/plots.py``: the
look, ``YScaler``, the time grid, shading, lanes, colours per device).
"""
from datetime import datetime
import math
import time
from typing import Iterable

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRect, QTimer
from PyQt6.QtWidgets import QAbstractScrollArea, QGraphicsSimpleTextItem, QGraphicsWidget, QLabel, QVBoxLayout, QWidget

from src.ui_common import theme
from src.ui_common.plots import (
    GAP_COLOR, LANE_MAX_PX, LANE_MIN_PX, PAUSE_COLOR, VIEW_GRID, VIEW_STACKED, Y_AUTO, Y_FIXED, LiveCurve, PlotSlot,
    ShadeItem, TimeAxisItem, TimeGridItem, YScaler, corner_labels, hover_line, lane_name, lane_transform,
    make_plot_item, marker_line, place_corner_labels, signal_color, stream_of, visible_extent,
)

try:
    import pylsl
except ImportError:
    pylsl = None

# How far behind the clock the window ends: covers the batching of samples on
# their way here, so curves reach the right edge and the view never jumps.
DISPLAY_DELAY_S = 0.3
FRAME_RATES = (10, 20, 30)
DEFAULT_FRAME_RATE = 10
# A gap: no sample for this many sample periods (at least GAP_MIN_S).
GAP_PERIODS = 5
GAP_MIN_S = 0.5
# The latest value in a plot's corner changes at most this often (readable, and cheaper).
VALUE_REFRESH_S = 0.25


class SignalBuffer:
    """Growable (timestamp, value) series backed by numpy arrays.

    Live samples occupy ``[_start, _end)`` of preallocated storage, so appending
    a batch and dropping the oldest samples are both amortized O(1) per sample:
    trimming only advances ``_start``. When storage runs out it is reallocated
    with headroom instead of compacted in place, because pyqtgraph keeps the
    arrays handed to ``setData`` and memory it already shows must not change.
    """

    _MIN_CAPACITY = 1024

    def __init__(self) -> None:
        self._timestamps = np.empty(self._MIN_CAPACITY)
        self._values = np.empty(self._MIN_CAPACITY)
        self._start = 0
        self._end = 0

    def __len__(self) -> int:
        return self._end - self._start

    @property
    def timestamps(self) -> np.ndarray:
        return self._timestamps[self._start:self._end]

    @property
    def values(self) -> np.ndarray:
        return self._values[self._start:self._end]

    def append(self, timestamps, values) -> None:
        count = len(timestamps)
        if count == 0:
            return
        if self._end + count > self._timestamps.size:
            self._reallocate(len(self) + count)
        self._timestamps[self._end:self._end + count] = timestamps
        self._values[self._end:self._end + count] = values
        self._end += count

    def trim(self, max_points: int) -> None:
        """Drop the oldest samples beyond ``max_points``."""
        overflow = len(self) - max_points
        if overflow > 0:
            self._start += overflow

    def trim_before(self, oldest: float) -> None:
        """Drop the samples older than ``oldest``."""
        if len(self) and self._timestamps[self._start] < oldest:
            self._start += int(np.searchsorted(self.timestamps, oldest, side="left"))

    def _reallocate(self, needed: int) -> None:
        size = len(self)
        capacity = max(self._MIN_CAPACITY, 2 * needed)
        timestamps = np.empty(capacity)
        values = np.empty(capacity)
        timestamps[:size] = self.timestamps
        values[:size] = self.values
        self._timestamps, self._values = timestamps, values
        self._start, self._end = 0, size


class SignalPlotPanel(QWidget):
    """Live preview: one plot per selected signal in 1-4 columns (``VIEW_GRID``), or one plot per
    stream with its selected channels stacked in lanes (``VIEW_STACKED``).

    Plots are keyed by their *plot key*: the signal key in the grid, the stream id
    (``device:stream``) when stacked; curves, buffers and Y scalers stay per signal.
    """

    _PEN_WIDTH = 1  # Qt draws 1 px lines fastest (no antialiasing: wider looked the same)
    _ACTIVE_ALPHA = 255
    _PAUSED_ALPHA = 115
    # Samples older than twice the window (at least this) are dropped.
    MIN_RETENTION_S = 30.0
    # Plots made per frame as they come on screen (making one takes ~12 ms).
    PLOTS_MADE_PER_FRAME = 16

    def __init__(self, parent=None):
        super().__init__(parent)

        self.window_seconds = 20.0
        self.frame_rate = DEFAULT_FRAME_RATE
        self._clock = time.time  # wall clock, the plots' time domain (tests set their own)
        self._columns = 2
        self._grid = True
        self._view = VIEW_GRID

        self._signal_buffers: dict[str, SignalBuffer] = {}
        self._stream_time_offsets: dict[str, float] = {}
        self._plots: dict[str, pg.PlotItem] = {}
        self._curves: dict[str, pg.PlotDataItem] = {}
        self._grids: dict[str, TimeGridItem] = {}
        self._scalers: dict[str, YScaler] = {}
        self._signal_order: list[str] = []
        self._selected_signals: set[str] = set()
        self._layout_keys: list[str] = []  # plot keys in the layout, in order
        self._plot_signals: dict[str, list[str]] = {}  # each plot's signals (stacked: its lanes, top first)
        self._slot_heights: dict[str, int] = {}
        self._lane_transforms: dict[str, tuple[float, float, float]] = {}  # per signal: (low, high, lanes)
        self._stacked_for_height = 0  # the viewport height the lanes were sized for
        # Each key's item in the grid (its plot, or a PlotSlot until made) and (row, column, bottom).
        self._slots: dict[str, QGraphicsWidget] = {}
        self._slot_places: dict[str, tuple[int, int, bool]] = {}
        self._plot_height = 180
        self._dirty_signals: set[str] = set()
        self._x_applied: dict[str, tuple[float, float]] = {}
        self._stream_y_modes: dict[str, tuple[str, tuple[float, float] | None]] = {}
        self._is_paused = False
        # Markers by id: (wall-clock time, label); lines only for those inside the window.
        self._marker_records: dict[int, tuple[float, str]] = {}
        self._marker_lines: dict[int, list[pg.InfiniteLine]] = {}
        self._marker_ids = 0
        # Per plot: its name and value labels (inside the plot), shading, hover line; units by key.
        self._labels: dict[str, tuple[QGraphicsSimpleTextItem, QGraphicsSimpleTextItem]] = {}
        self._shades: dict[str, ShadeItem] = {}
        self._hover_lines: dict[str, pg.InfiniteLine] = {}
        self._units: dict[str, str] = {}
        # Missing data by stream (start, end), the start of a stall still going on, pauses.
        self._gaps: dict[str, list[tuple[float, float]]] = {}
        self._stalled: dict[str, float] = {}
        self._pauses: list[list] = []  # [start, end or None]
        self._stream_last: dict[str, float] = {}
        self._stream_periods: dict[str, float] = {}
        # The mouse over a plot (scene position), for the hover readout.
        self._hover_pos: QPointF | None = None
        self._value_times: dict[str, float] = {}  # when each plot's latest value was shown

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(8)

        self._empty_label = QLabel("No signals selected")
        self._layout.addWidget(self._empty_label)

        self._figure = pg.GraphicsLayoutWidget()
        self._figure.setBackground(theme.TOKENS.surface)
        self._figure.setFont(theme.plot_font())
        self._figure.scene().sigMouseMoved.connect(self._on_mouse_moved)
        self._figure.viewport().installEventFilter(self)  # the mouse leaving: no readout
        self._layout.addWidget(self._figure, stretch=1)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._render_frame)
        self._timer.start(int(1000 / self.frame_rate))

    # ── settings ───────────────────────────────────────────────────────────

    @property
    def retention_seconds(self) -> float:
        return max(2 * self.window_seconds, self.MIN_RETENTION_S)

    def clear(self) -> None:
        self._figure.clear()
        self._signal_buffers.clear()
        self._stream_time_offsets.clear()
        self._plots.clear()
        self._curves.clear()
        self._grids.clear()
        self._scalers.clear()
        self._signal_order.clear()
        self._selected_signals.clear()
        self._layout_keys.clear()
        self._slots.clear()
        self._slot_places.clear()
        self._plot_signals.clear()
        self._slot_heights.clear()
        self._lane_transforms.clear()
        self._dirty_signals.clear()
        self._x_applied.clear()
        self._is_paused = False
        self._marker_lines.clear()
        self._marker_records.clear()
        self._labels.clear()
        self._shades.clear()
        self._hover_lines.clear()
        self._gaps.clear()
        self._stalled.clear()
        self._pauses.clear()
        self._stream_last.clear()
        self._stream_periods.clear()
        self._hover_pos = None
        self._value_times.clear()
        self.setMinimumHeight(0)
        self._figure.setMinimumHeight(0)
        self._update_empty_state()

    def set_window_seconds(self, seconds: float) -> None:
        self.window_seconds = max(1.0, float(seconds))
        self._dirty_signals.update(self._selected_signals)

    def set_frame_rate(self, frames_per_second: int) -> None:
        self.frame_rate = max(1, int(frames_per_second))
        self._timer.setInterval(int(1000 / self.frame_rate))

    def set_grid(self, shown: bool) -> None:
        self._grid = bool(shown)
        for grid in self._grids.values():
            grid.setVisible(self._grid)

    def set_paused(self, paused: bool) -> None:
        """Dim the curves while paused, and shade the paused time."""
        paused = bool(paused)
        if paused and not self._is_paused:
            self._pauses.append([self._clock(), None])
        elif not paused and self._is_paused and self._pauses and self._pauses[-1][1] is None:
            self._pauses[-1][1] = self._clock()
        self._is_paused = paused
        for signal_key, curve in self._curves.items():
            curve.setPen(self._build_curve_pen(signal_key))

    def set_signal_units(self, units: dict[str, str]) -> None:
        """Each signal's unit (``device:stream:signal`` -> e.g. ``%``), shown with its value."""
        self._units.update({key: str(unit) for key, unit in units.items() if unit})

    def set_stream_stalled(self, stream_id: str, stalled: bool) -> None:
        """A stream (``device:stream``) stopped sending (shaded until it sends again) or is back."""
        if stalled:
            self._stalled.setdefault(stream_id, self._stream_last.get(stream_id, self._clock() - DISPLAY_DELAY_S))
        else:
            self._stalled.pop(stream_id, None)

    @property
    def view(self) -> str:
        return self._view

    def set_view(self, view: str) -> None:
        """``VIEW_GRID`` or ``VIEW_STACKED`` (anything else: the grid). Plots are made anew."""
        view = VIEW_STACKED if view == VIEW_STACKED else VIEW_GRID
        if view == self._view:
            return
        self._view = view
        for plot_key in list(self._plots):
            self._forget_plot(plot_key)
        self._relayout_visible_plots()

    def _forget_plot(self, plot_key: str) -> None:
        """Drop a made plot and everything on it (it is made again when needed)."""
        plot = self._plots.pop(plot_key, None)
        if plot is None:
            return
        for marker_id, lines in self._marker_lines.items():
            lines[:] = [line for line in lines if line.getViewBox() is not plot.getViewBox()]
        for signal in self._plot_signals.get(plot_key, [plot_key]):
            if self._curves.get(signal) is not None and self._curves[signal].getViewBox() is plot.getViewBox():
                self._curves.pop(signal, None)
                self._scalers.pop(signal, None)
                self._lane_transforms.pop(signal, None)
                self._dirty_signals.add(signal)
        for store in (self._grids, self._labels, self._shades, self._hover_lines,
                      self._x_applied, self._value_times):
            store.pop(plot_key, None)
        if plot in self._figure.ci.items:  # still in the layout (not after a relayout's clear)
            self._figure.ci.removeItem(plot)
        if self._slots.get(plot_key) is plot:
            self._slots.pop(plot_key, None)

    def set_columns(self, columns: int) -> None:
        normalized = max(1, min(4, int(columns)))
        if self._columns == normalized:
            return
        self._columns = normalized
        self._relayout_visible_plots()

    def set_y_mode(self, stream_id: str, mode: str) -> None:
        """Y scaling of a stream's plots (``device:stream``): auto, symmetric, or fixed at its current range."""
        for key, scaler in self._scalers.items():
            if key.rsplit(":", 1)[0] != stream_id:
                continue
            fixed = scaler.range if mode == Y_FIXED else None
            scaler.set_mode(mode, fixed)
            if mode == Y_FIXED and fixed is None:
                scaler.mode = Y_AUTO  # nothing shown yet: keep scaling
        self._stream_y_modes[stream_id] = (mode, None)
        self._dirty_signals.update(k for k in self._selected_signals if k.rsplit(":", 1)[0] == stream_id)

    def y_mode(self, stream_id: str) -> str:
        return self._stream_y_modes.get(stream_id, (Y_AUTO, None))[0]

    def configure_signals(self, signal_keys: Iterable[str]) -> None:
        for signal_key in signal_keys:
            if signal_key not in self._signal_buffers:
                self._signal_buffers[signal_key] = SignalBuffer()
            if signal_key not in self._signal_order:
                self._signal_order.append(signal_key)

    def set_selected_signals(self, signal_keys: Iterable[str]) -> None:
        self._selected_signals = set(signal_keys)
        self._dirty_signals.update(self._selected_signals)
        self._relayout_visible_plots()  # plots are made when they come on screen
        self._update_empty_state()

    # ── markers ────────────────────────────────────────────────────────────

    def add_marker_line(self, timestamp: float, label: str) -> None:
        """A dashed vertical line at ``timestamp`` (wall clock, the plots' domain) on every plot.

        Drawn while the marker is inside the window: it enters at the right
        edge when the display reaches its time, and its lines are removed once
        it has scrolled out.
        """
        self._marker_ids += 1
        self._marker_records[self._marker_ids] = (float(timestamp), str(label))

    def _update_markers(self, left: float, right: float) -> None:
        oldest = right - self.retention_seconds
        for marker_id, (stamp, label) in list(self._marker_records.items()):
            inside = left <= stamp <= right + DISPLAY_DELAY_S
            drawn = marker_id in self._marker_lines
            if inside and not drawn:
                self._marker_lines[marker_id] = [
                    self._add_marker_line_to(key, stamp, label) for key in self._layout_keys if key in self._plots
                ]
            elif not inside and drawn:
                self._remove_marker_lines(marker_id)
            if stamp < oldest:
                self._marker_records.pop(marker_id, None)

    def _add_marker_line_to(self, key: str, stamp: float, label: str) -> pg.InfiniteLine:
        line = marker_line(stamp, label)
        self._plots[key].addItem(line)
        return line

    def _remove_marker_lines(self, marker_id: int) -> None:
        for line in self._marker_lines.pop(marker_id, []):
            view = line.getViewBox()
            if view is not None:
                view.removeItem(line)

    def marker_line_count(self) -> int:
        return sum(len(lines) for lines in self._marker_lines.values())

    # ── data ───────────────────────────────────────────────────────────────

    def append_batch(self, samples: list[tuple[float, dict[str, float]]]) -> None:
        for timestamp, sample_values in samples:
            for signal_key, value in sample_values.items():
                if signal_key not in self._signal_buffers:
                    self.configure_signals([signal_key])
                self._append_values(signal_key, [timestamp], [value])

    def append_device_rows(self, rows, signal_keys: list[str]) -> None:
        """A batch of one stream: ``[timestamp, *values]`` rows (a 2-D array or lists)."""
        if rows is None or len(rows) == 0 or not signal_keys:
            return

        self.configure_signals(signal_keys)
        block = rows if isinstance(rows, np.ndarray) else None
        if block is None:
            try:
                # Rows of one stream normally all carry [timestamp, *values] for the
                # same channel list: convert the batch once and append per column.
                block = np.asarray(rows, dtype=np.float64)
            except ValueError:
                block = None

        if block is not None and block.ndim == 2:
            stream_id = signal_keys[0].rsplit(":", 1)[0]
            time_offset = self._stream_time_offset(stream_id, float(block[-1, 0]))
            timestamps = block[:, 0] + time_offset
            count = min(len(signal_keys), block.shape[1] - 1)
            self._break_at_gap(stream_id, timestamps, signal_keys[:count])
            for index in range(count):
                self._append_values(signal_keys[index], timestamps, block[:, index + 1])
            return

        # Ragged rows (a sample with more or fewer values than channels): append
        # each row's values one by one, as many as the row carries.
        stream_id = signal_keys[0].rsplit(":", 1)[0]
        time_offset = self._stream_time_offset(stream_id, float(rows[-1][0]))
        for row in rows:
            if len(row) < 2:
                continue
            timestamp = float(row[0]) + time_offset
            for index in range(min(len(signal_keys), len(row) - 1)):
                self._append_values(signal_keys[index], [timestamp], [row[index + 1]])

    def _stream_time_offset(self, stream_id: str, latest_timestamp: float) -> float:
        """Per-stream offset that rebases incoming timestamps to wall clock.

        Streams may stamp samples in different clock domains (e.g. LSL
        local_clock vs. a source's own clock); without a common domain,
        curves sharing a column x-range can fall outside the visible window.
        """
        now = time.time()
        offset = self._stream_time_offsets.get(stream_id)
        tolerance = max(5.0, self.window_seconds)
        if offset is None or abs(latest_timestamp + offset - now) > tolerance:
            offset = self._classify_domain_offset(latest_timestamp, now, tolerance)
            self._stream_time_offsets[stream_id] = offset
        return offset

    @staticmethod
    def _classify_domain_offset(latest_timestamp: float, now: float, tolerance: float) -> float:
        """Pick the wall-clock offset for the clock domain a timestamp belongs to.

        Offsets must be pure clock differences shared by every stream in a
        domain — deriving them from batch arrival times would bake each
        stream's startup backlog/latency into a permanent relative shift.
        """
        candidates = [0.0]  # Already in Unix/wall-clock domain.
        if pylsl is not None:
            candidates.append(now - pylsl.local_clock())  # LSL local_clock domain.

        best = min(candidates, key=lambda offset: abs(latest_timestamp + offset - now))
        if abs(latest_timestamp + best - now) <= tolerance:
            return best
        # Unknown domain: anchor this stream's newest sample to "now".
        return now - latest_timestamp

    def _break_at_gap(self, stream_id: str, timestamps: np.ndarray, keys: list[str]) -> None:
        """Missing data before this batch: break the curves (a NaN) and remember the gap to shade."""
        if len(timestamps) > 1:
            period = float(np.median(np.diff(timestamps)))
            if period > 0:
                previous = self._stream_periods.get(stream_id, period)
                self._stream_periods[stream_id] = 0.8 * previous + 0.2 * period
        last = self._stream_last.get(stream_id)
        first = float(timestamps[0])
        self._stream_last[stream_id] = float(timestamps[-1])
        if last is None:
            return
        threshold = max(GAP_PERIODS * self._stream_periods.get(stream_id, 0.0), GAP_MIN_S)
        if first - last > threshold:
            self._gaps.setdefault(stream_id, []).append((last, first))
            for key in keys:
                self._append_values(key, [last + 1e-6], [np.nan])

    def _shade_spans(self, key: str):
        """The spans to shade on a plot: its stream's gaps and stall, and the pauses."""
        stream_id = stream_of(key)
        gap_color, pause_color = GAP_COLOR, PAUSE_COLOR
        now = self._clock()
        spans = [(start, end, gap_color) for start, end in self._gaps.get(stream_id, [])]
        if stream_id in self._stalled:
            spans.append((self._stalled[stream_id], now, gap_color))
        spans += [(start, end if end is not None else now, pause_color) for start, end in self._pauses]
        return spans

    def gap_spans(self, stream_id: str) -> list[tuple[float, float]]:
        return list(self._gaps.get(stream_id, []))

    def _append_values(self, signal_key: str, timestamps, values) -> None:
        buffer = self._signal_buffers[signal_key]
        buffer.append(timestamps, values)
        if len(buffer):
            buffer.trim_before(float(buffer.timestamps[-1]) - self.retention_seconds)
        self._dirty_signals.add(signal_key)

    # ── plots ──────────────────────────────────────────────────────────────

    def _ensure_plot(self, signal_key: str) -> None:
        """Make the plot of a plot key (a signal in the grid, a stream when stacked)."""
        if signal_key in self._plots:
            return
        signals = self._plot_signals.get(signal_key, [signal_key])
        stacked = self._view == VIEW_STACKED

        # The frame loop sets both ranges. Stacked: a lane per channel, top first.
        plot_item = make_plot_item(TimeAxisItem(orientation="bottom"), lanes=signals if stacked else None)
        view_box = plot_item.getViewBox()

        shade = ShadeItem()
        plot_item.addItem(shade, ignoreBounds=True)
        self._shades[signal_key] = shade
        self._add_labels(signal_key, view_box)

        grid = TimeGridItem()
        grid.setVisible(self._grid)
        plot_item.addItem(grid, ignoreBounds=True)

        for signal in signals:
            curve = LiveCurve([], [], pen=self._build_curve_pen(signal))
            plot_item.addItem(curve)
            curve.setClipToView(True)
            curve.setDownsampling(auto=True, method="peak")  # about two points per pixel column
            scaler = YScaler()
            mode = self._stream_y_modes.get(stream_of(signal), (Y_AUTO, None))[0]
            if mode != Y_FIXED:
                scaler.set_mode(mode)
            self._curves[signal] = curve
            self._scalers[signal] = scaler
            self._lane_transforms.pop(signal, None)
            self._dirty_signals.add(signal)

        self._plots[signal_key] = plot_item
        self._grids[signal_key] = grid

    def _add_labels(self, key: str, view_box) -> None:
        """The signal's name (top left) and its latest value (top right), inside the plot.

        Stacked: the stream's name, and the hover readout of the lane under the mouse.
        """
        device, stream, signal = (key.split(":", 2) + ["", ""])[:3]
        title = f"{signal}   {device} · {stream}" if signal else f"{device} · {stream}"
        color = theme.TOKENS.text if self._view == VIEW_STACKED else self._pen_color_for_signal(key)
        self._labels[key] = corner_labels(view_box, title, color)
        view_box.sigResized.connect(lambda _view, key=key: self._place_labels(key))
        self._place_labels(key)

    def _place_labels(self, key: str) -> None:
        labels = self._labels.get(key)
        if labels is not None:
            place_corner_labels(labels)

    def name_label(self, key: str) -> str:
        return self._labels[key][0].text() if key in self._labels else ""

    def value_label(self, key: str) -> str:
        return self._labels[key][1].text() if key in self._labels else ""

    def _show_value(self, key: str, text: str) -> None:
        label = self._labels[key][1]
        if label.text() != text:
            label.setText(text)
            self._place_labels(key)

    def _format_value(self, key: str, value: float) -> str:
        if not math.isfinite(value):
            return "–"
        unit = self._units.get(key, "")
        return f"{value:.4g} {unit}".strip()

    # ── hover readout ──────────────────────────────────────────────────────

    def _on_mouse_moved(self, scene_pos) -> None:
        self._hover_pos = QPointF(scene_pos)
        if self._hovered_key() is None:
            self._hover_pos = None
        self._update_hover()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._figure.viewport() and event.type() == QEvent.Type.Leave:
            self._hover_pos = None
            self._update_hover()
        return super().eventFilter(watched, event)

    def _hovered_key(self) -> str | None:
        if self._hover_pos is None:
            return None
        for key in self._layout_keys:
            plot = self._plots.get(key)
            if plot is not None and self._slots.get(key) is plot and \
                    plot.getViewBox().sceneBoundingRect().contains(self._hover_pos):
                return key
        return None

    def hover_time(self) -> float | None:
        """The time under the mouse (the plots' time domain), or None."""
        key = self._hovered_key()
        if key is None:
            return None
        return float(self._plots[key].getViewBox().mapSceneToView(self._hover_pos).x())

    def _update_hover(self, keys: list[str] | None = None, force: bool = True) -> None:
        """A line at the time under the mouse on every plot shown, and their values at that time.

        Without the mouse each plot shows its latest value, renewed every ``VALUE_REFRESH_S``
        (or at once when ``force``).
        """
        hovered = self._hovered_key()
        at = self.hover_time()
        wall = time.monotonic()
        for key in keys if keys is not None else self._visible_keys():
            if key not in self._plots or self._slots.get(key) is not self._plots[key]:
                continue
            line = self._hover_lines.get(key)
            if at is None:
                if line is not None:
                    line.hide()
                if force or wall - self._value_times.get(key, -math.inf) >= VALUE_REFRESH_S:
                    self._value_times[key] = wall
                    self._show_value(key, self._latest_text(key))
                continue
            if line is None:
                line = hover_line()
                self._plots[key].addItem(line, ignoreBounds=True)
                self._hover_lines[key] = line
            line.setPos(at)
            line.show()
            if self._view == VIEW_STACKED:
                # The lane under the mouse, on its plot only.
                lane = self.hovered_lane() if key == hovered else None
                text = f"{lane_name(lane)}: {self._value_at(lane, at)}" if lane else ""
            else:
                text = self._value_at(key, at)
            if key == hovered:
                clock = datetime.fromtimestamp(at)
                text = f"{clock:%H:%M:%S}.{clock.microsecond // 100000}   {text}"
            self._show_value(key, text)

    def _value_at(self, signal: str, at: float) -> str:
        """A signal's sample nearest to the time ``at``, formatted."""
        buffer = self._signal_buffers.get(signal)
        if buffer is None or not len(buffer):
            return "–"
        index = int(np.clip(np.searchsorted(buffer.timestamps, at), 0, len(buffer) - 1))
        if index > 0 and abs(buffer.timestamps[index - 1] - at) < abs(buffer.timestamps[index] - at):
            index -= 1
        return self._format_value(signal, float(buffer.values[index]))

    def hovered_lane(self) -> str | None:
        """Stacked: the signal whose lane is under the mouse, or None."""
        key = self._hovered_key()
        if key is None or self._view != VIEW_STACKED:
            return None
        signals = self._plot_signals.get(key, [])
        y = self._plots[key].getViewBox().mapSceneToView(self._hover_pos).y()
        index = len(signals) - 1 - math.floor(y)
        return signals[index] if 0 <= index < len(signals) else None

    def _latest_text(self, key: str) -> str:
        buffer = self._signal_buffers.get(key)
        if buffer is None or not len(buffer):
            return ""
        values = buffer.values[-50:]
        finite = values[np.isfinite(values)]
        return self._format_value(key, float(finite[-1])) if len(finite) else "–"

    def _visible_keys(self) -> list[str]:
        """The plots on screen (none while the panel is hidden)."""
        if not self.isVisible() or not self._layout_keys or self.window().isMinimized():
            return []
        region = self._shown_rect()
        if region.isEmpty():
            return []
        visible = []
        for key in self._layout_keys:
            rect = self._figure.mapFromScene(self._slots[key].sceneBoundingRect()).boundingRect()
            if rect.intersects(region):
                visible.append(key)
        return visible

    def _make_plot(self, key: str) -> None:
        """Put the real plot in a key's place in the grid (it stays made)."""
        self._ensure_plot(key)
        plot = self._plots[key]
        slot = self._slots.get(key)
        row, column, is_bottom = self._slot_places[key]
        if slot is not plot:
            if slot is not None:
                self._figure.ci.removeItem(slot)
            self._place(key, plot, row, column, is_bottom)
        for marker_id, lines in self._marker_lines.items():  # markers already in the window
            stamp, label = self._marker_records[marker_id]
            lines.append(self._add_marker_line_to(key, stamp, label))

    def _place(self, key: str, item: QGraphicsWidget, row: int, column: int, is_bottom: bool) -> None:
        height = self._slot_heights.get(key, self._plot_height)
        item.setMinimumHeight(height)
        item.setMaximumHeight(height)
        self._figure.addItem(item, row=row, col=column)
        self._slots[key] = item
        if isinstance(item, pg.PlotItem):
            # Time labels only under the last plot of each column (all show the same window).
            item.showAxis("bottom", is_bottom)
            item.getAxis("bottom").setStyle(showValues=is_bottom)

    def _shown_rect(self) -> QRect:
        """The part of the figure on screen: inside the scroll area's viewport, if there is one."""
        rect = self._figure.rect()
        widget = self.parentWidget()
        while widget is not None and not isinstance(widget, QAbstractScrollArea):
            widget = widget.parentWidget()
        if widget is None:
            return rect
        viewport = widget.viewport()
        top_left = self._figure.mapFrom(viewport, QPoint(0, 0))
        return rect.intersected(QRect(top_left, viewport.size()))

    def _render_frame(self) -> None:
        """One frame: the window ends at now - DISPLAY_DELAY_S for every plot on screen."""
        right = self._clock() - DISPLAY_DELAY_S
        left = right - self.window_seconds
        if self._view == VIEW_STACKED and self._layout_keys and                 abs(self._screen_height() - self._stacked_for_height) > 4:
            self._relayout_visible_plots()  # the screen got higher or lower: lanes to fit
        visible = self._visible_keys()
        for key in [k for k in visible if k not in self._plots or self._slots.get(k) is not self._plots[k]][
                :self.PLOTS_MADE_PER_FRAME]:
            self._make_plot(key)
        shown = [key for key in visible if key in self._plots and self._slots.get(key) is self._plots[key]]
        for key in shown:
            self._render_plot(key, left, right)
        self._update_hover(shown, force=False)  # values: latest, or at the time under the mouse
        self._update_markers(left, right)
        self._forget_old_spans(right - self.retention_seconds)
        for key in shown:
            self._shades[key].set_spans(self._shade_spans(key))

    def _forget_old_spans(self, oldest: float) -> None:
        for stream_id, gaps in self._gaps.items():
            gaps[:] = [gap for gap in gaps if gap[1] >= oldest]
        self._pauses[:] = [p for p in self._pauses if p[1] is None or p[1] >= oldest]

    def _render_plot(self, key: str, left: float, right: float) -> None:
        plot = self._plots[key]
        moved = False
        if self._x_applied.get(key) != (left, right):
            plot.setXRange(left, right, padding=0.0)
            self._x_applied[key] = (left, right)
            moved = True
        if self._view == VIEW_STACKED:
            signals = self._plot_signals.get(key, [])
            lanes = self._visible_lanes(key)
            for index, signal in enumerate(signals):
                curve = self._curves.get(signal)
                if curve is not None and curve.isVisible() != (index in lanes):
                    curve.setVisible(index in lanes)  # lanes scrolled out of sight are not painted
                    if index in lanes:
                        self._dirty_signals.add(signal)  # what it draws is worked out again
            for index in lanes:
                y_range = self._render_curve(signals[index], left, right)
                if y_range is not None:
                    self._set_lane(signals[index], index, len(signals), y_range)
        else:
            y_range = self._render_curve(key, left, right)
            if y_range is not None:
                plot.setYRange(y_range[0], y_range[1], padding=0.0)
                moved = True
        if moved:
            # Apply the new ranges now: pyqtgraph would do it while painting and
            # then paint a second time for the items it moved.
            plot.getViewBox().updateMatrix()

    def _render_curve(self, signal: str, left: float, right: float) -> tuple[float, float] | None:
        """New data for a signal's curve if it has any; its new Y range if that changed."""
        curve, buffer = self._curves.get(signal), self._signal_buffers.get(signal)
        if curve is None or buffer is None:
            return None
        times, values = buffer.timestamps, buffer.values
        if signal in self._dirty_signals:
            # A little before the window too, so the curve enters from the left edge.
            start = int(np.searchsorted(times, left - self.window_seconds * 0.1, side="left"))
            curve.setData(times[start:], values[start:])
            self._dirty_signals.discard(signal)
        low, high = visible_extent(times, values, left, right)
        return self._scalers[signal].update(low, high)

    def _set_lane(self, signal: str, index: int, lanes: int, y_range: tuple[float, float]) -> None:
        """Scale and move a signal's curve into its lane (no data copied: the curve's transform)."""
        low, high = y_range
        self._curves[signal].setTransform(lane_transform(index, lanes, low, high))
        self._lane_transforms[signal] = (low, high, lanes)

    def lane_bounds(self, signal: str) -> tuple[float, float] | None:
        """Stacked: where a signal's Y range is drawn in its plot (lane units), or None."""
        transform = self._curves[signal].transform() if signal in self._curves else None
        if transform is None or signal not in self._lane_transforms:
            return None
        low, high, _ = self._lane_transforms[signal]
        return transform.map(QPointF(0, low)).y(), transform.map(QPointF(0, high)).y()

    def _visible_lanes(self, key: str) -> range:
        """Stacked: the lanes (indexes, top first) of a plot inside the scroll area's viewport."""
        lanes = len(self._plot_signals.get(key, []))
        shown = self._shown_rect()
        if shown.isEmpty() or not lanes:
            return range(0)
        view = self._plots[key].getViewBox()
        top = view.mapSceneToView(self._figure.mapToScene(shown.topLeft())).y()
        bottom = view.mapSceneToView(self._figure.mapToScene(shown.bottomLeft())).y()
        top, bottom = min(lanes, top), max(0.0, bottom)
        if top <= bottom:
            return range(0)
        # Lane i spans y from lanes-1-i to lanes-i.
        return range(max(0, math.floor(lanes - 1 - top) + 1), min(lanes, math.ceil(lanes - bottom)))

    def _latest_plotted_timestamp(self) -> float | None:
        """Newest sample timestamp across visible signals (wall-clock domain)."""
        latest: float | None = None
        for signal_key in self._selected_signals:
            buffer = self._signal_buffers.get(signal_key)
            if buffer is not None and len(buffer):
                tail = float(buffer.timestamps[-1])
                if latest is None or tail > latest:
                    latest = tail
        return latest

    def _build_curve_pen(self, signal_key: str):
        color = pg.mkColor(self._pen_color_for_signal(signal_key))
        color.setAlpha(self._PAUSED_ALPHA if self._is_paused else self._ACTIVE_ALPHA)
        return pg.mkPen(color=color, width=self._PEN_WIDTH)

    def _pen_color_for_signal(self, signal_key: str) -> str:
        """One colour family per device (its hue), its channels in shades of it; stable per signal."""
        device = signal_key.split(":", 1)[0]
        devices: list[str] = []
        for key in self._signal_order:
            name = key.split(":", 1)[0]
            if name not in devices:
                devices.append(name)
        device_index = devices.index(device) if device in devices else len(devices)
        siblings = [k for k in self._signal_order if k.split(":", 1)[0] == device]
        channel_index = siblings.index(signal_key) if signal_key in siblings else 0
        return signal_color(device_index, channel_index)

    def _relayout_visible_plots(self) -> None:
        # Marker lines are redrawn on the plots of the new layout by the next frame.
        for marker_id in list(self._marker_lines):
            self._remove_marker_lines(marker_id)
        self._figure.clear()
        self._x_applied.clear()
        self._dirty_signals.update(self._selected_signals)

        signal_keys = self._ordered_selected_signal_keys()
        if self._view == VIEW_STACKED:
            self._relayout_stacked(signal_keys)
            return
        visible_keys = signal_keys
        self._plot_signals = {}
        self._layout_keys = visible_keys
        self._slots.clear()
        self._slot_places.clear()
        self._slot_heights.clear()

        # The labels are inside the plots (no title row): the curve has the whole height. Not
        # lower plots: each plot on screen costs drawing time, more rows would cost more CPU.
        plot_height = {
            1: 320,
            2: 220,
            3: 180,
            4: 150,
        }.get(self._columns, 180)

        if self._columns in (1, 2):
            # Keep plot rows compact enough so 4 rows can fit in the viewport without scrolling.
            plot_height = min(plot_height, self._max_plot_height_for_rows(4))

        self._plot_height = plot_height
        rows = (len(visible_keys) + self._columns - 1) // self._columns
        for index, signal_key in enumerate(visible_keys):
            row = index // self._columns
            column = index % self._columns
            column_count = len(range(column, len(visible_keys), self._columns))
            is_bottom = row == column_count - 1
            self._slot_places[signal_key] = (row, column, is_bottom)
            # A plot already made goes back in; the others get a light placeholder.
            item = self._plots.get(signal_key) or PlotSlot(plot_height)
            self._place(signal_key, item, row, column, is_bottom)

        if rows > 0:
            vertical_spacing = 8
            panel_height = rows * plot_height + (rows - 1) * vertical_spacing + 8
            self._figure.setMinimumHeight(panel_height)
            self.setMinimumHeight(panel_height)
        else:
            self._figure.setMinimumHeight(0)
            self.setMinimumHeight(0)

    def _relayout_stacked(self, signal_keys: list[str]) -> None:
        """One plot per stream, one under the other, its lanes as high as the screen allows."""
        streams: dict[str, list[str]] = {}
        for key in signal_keys:
            streams.setdefault(stream_of(key), []).append(key)
        for stream_id in list(self._plots):
            if streams.get(stream_id) != self._plot_signals.get(stream_id):
                self._forget_plot(stream_id)  # other lanes now: made again
        self._plot_signals = streams
        self._layout_keys = list(streams)
        self._slots.clear()
        self._slot_places.clear()
        self._slot_heights.clear()

        axis_px, padding, spacing = 26, 10, 8
        count = len(streams)
        lane_count = sum(len(signals) for signals in streams.values())
        self._stacked_for_height = self._screen_height()
        room = (self._stacked_for_height or 600) - 8 - axis_px - count * padding - max(0, count - 1) * spacing
        lane_px = int(min(LANE_MAX_PX, max(LANE_MIN_PX, room / lane_count))) if lane_count else LANE_MIN_PX
        total = 8
        for row, (stream_id, signals) in enumerate(streams.items()):
            is_bottom = row == count - 1
            height = len(signals) * lane_px + padding + (axis_px if is_bottom else 0)
            self._slot_heights[stream_id] = height
            self._slot_places[stream_id] = (row, 0, is_bottom)
            self._place(stream_id, self._plots.get(stream_id) or PlotSlot(height), row, 0, is_bottom)
            total += height + spacing
        self._figure.setMinimumHeight(total if count else 0)
        self.setMinimumHeight(total if count else 0)

    def _screen_height(self) -> int:
        """The height the plots have on screen: the scroll area's viewport (not the panel, which
        is as high as its plots), 0 if not in one."""
        parent = self.parentWidget()
        return parent.height() if parent is not None and parent is not self.window() else 0

    def _max_plot_height_for_rows(self, rows: int) -> int:
        """The plot height at which ``rows`` rows fit in the current viewport height."""
        parent_height = self.parentWidget().height() if self.parentWidget() else 0
        viewport_height = max(parent_height, self.height(), 0)
        if viewport_height <= 0:
            return 180

        vertical_spacing = 8
        reserved_padding = 8
        max_height = (viewport_height - reserved_padding - (rows - 1) * vertical_spacing) // rows
        return max(110, int(max_height))

    def _update_empty_state(self) -> None:
        self._empty_label.setVisible(len(self._selected_signals) == 0)

    def _ordered_selected_signal_keys(self) -> list[str]:
        ordered_keys = [key for key in self._signal_order if key in self._selected_signals]
        known = set(ordered_keys)
        for key in self._selected_signals:
            if key not in known:
                ordered_keys.append(key)
        return ordered_keys
