"""The whole session under the plots, with the time window on it.

It draws one signal's envelope (its lowest and highest value in each of about
``BUCKETS`` slices of the session) and shades that stream's gaps; events in
the groups shown are short ticks along its top (accent: markers and notes,
muted: the recorder's), pauses are shaded. The window
shown by the plots is a region on it: drag it to move the window, drag its
edges to make it longer or shorter, click elsewhere to centre the window
there; ``window_changed`` tells the session window.
"""
from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QHBoxLayout, QWidget

from src.recording_io import MARKER, NOTE, PAUSE, SYSTEM, Event, Span
from src.ui_common import theme
from src.ui_common.plots import GAP_COLOR, PAUSE_COLOR, ShadeItem, make_plot_item, signal_color
from src.viewer.time_axis import ElapsedAxisItem

BUCKETS = 1500
HEIGHT = 84
# Event ticks: from this part of the bar's height to its top.
TICK_SPAN = (0.78, 1.0)


def envelope(times: np.ndarray, values: np.ndarray, low: float, high: float,
             buckets: int = BUCKETS) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per slice of ``low``..``high``: its middle, and the lowest and highest finite value in it
    (NaN for a slice without samples)."""
    edges = np.linspace(low, high, buckets + 1)
    middles = (edges[:-1] + edges[1:]) / 2
    lows = np.full(buckets, np.nan)
    highs = np.full(buckets, np.nan)
    keep = np.isfinite(values) & (times >= low) & (times <= high)
    times, values = times[keep], values[keep]
    if len(times) and high > low:
        # Times are sorted, so each slice's samples are one run: reduce each run.
        slices = np.minimum(((times - low) / (high - low) * buckets).astype(int), buckets - 1)
        filled, starts = np.unique(slices, return_index=True)
        lows[filled] = np.minimum.reduceat(values, starts)
        highs[filled] = np.maximum.reduceat(values, starts)
    return middles, lows, highs


class OverviewBar(QWidget):
    window_changed = pyqtSignal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(HEIGHT)
        self.signal_key = ""
        self._limits = (0.0, 1.0)
        self._applying = False
        self._gaps: list = []
        self._pauses: list = []
        self._ticks: list[pg.InfiniteLine] = []

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._figure = pg.GraphicsLayoutWidget()
        self._figure.setBackground(theme.TOKENS.surface)
        self._figure.setFont(theme.plot_font())
        self._axis = ElapsedAxisItem(0.0, orientation="bottom")
        self.plot = make_plot_item(self._axis)
        self.plot.hideAxis("left")
        self._figure.addItem(self.plot)
        layout.addWidget(self._figure)

        self.shade = ShadeItem()
        self.plot.addItem(self.shade, ignoreBounds=True)
        self.curve = pg.PlotDataItem([], [], connect="pairs", pen=pg.mkPen(theme.TOKENS.muted, width=1))
        self.plot.addItem(self.curve)
        self.label = pg.TextItem("", color=theme.TOKENS.muted, anchor=(0, 0))
        self.label.setFont(theme.plot_font())
        self.label.setParentItem(self.plot.getViewBox())
        self.label.setPos(4, 0)

        fill = QColor(theme.TOKENS.accent)
        fill.setAlpha(46)
        edge = QColor(theme.TOKENS.accent)
        self.region = pg.LinearRegionItem(values=(0.0, 1.0), brush=pg.mkBrush(fill),
                                          pen=pg.mkPen(edge, width=2), hoverBrush=pg.mkBrush(fill.lighter(130)))
        self.region.setZValue(10)
        self.region.sigRegionChanged.connect(self._on_region_changed)
        self.plot.addItem(self.region, ignoreBounds=True)
        self.plot.scene().sigMouseClicked.connect(self._on_clicked)

    def set_session(self, start: float, limits: tuple[float, float]) -> None:
        self._axis.start = float(start)
        self._limits = (float(limits[0]), float(limits[1]))
        self.region.setBounds(self._limits)
        self.plot.setXRange(*self._limits, padding=0.0)

    def set_signal(self, key: str, times: np.ndarray | None, values: np.ndarray | None,
                   color_index: tuple[int, int] = (0, 0), gaps=()) -> None:
        """Draw ``key``'s envelope (no data yet: only its name)."""
        self.signal_key = key
        device, stream, signal = (key.split(":", 2) + ["", ""])[:3]
        self.label.setText(f"{signal}   {device} · {stream}" if key else "")
        if times is None or values is None or not len(times):
            self.curve.setData([], [])
            self._gaps = []
            self._shade()
            return
        middles, lows, highs = envelope(times, values, *self._limits)
        keep = np.isfinite(lows)
        xs = np.repeat(middles[keep], 2)
        ys = np.column_stack([lows[keep], highs[keep]]).ravel()
        self.curve.setData(xs, ys)
        self.curve.setPen(pg.mkPen(signal_color(*color_index), width=1))
        self._gaps = [(start, end, GAP_COLOR) for start, end in gaps]
        self._shade()
        if keep.any():
            low, high = float(np.nanmin(lows)), float(np.nanmax(highs))
            pad = (high - low) * 0.08 or 1.0
            self.plot.setYRange(low - pad, high + pad, padding=0.0)

    def set_events(self, events: list[Event], spans: list[Span], groups: set[str]) -> None:
        """Ticks for the events in ``groups`` (markers, notes, the recorder's own with a label); pauses shaded."""
        for tick in self._ticks:
            self.plot.removeItem(tick)
        self._ticks = []
        for event in events:
            if event.category not in groups or (event.category == SYSTEM and not event.label):
                continue
            accent = event.category in (MARKER, NOTE)
            color = theme.TOKENS.accent if accent else theme.TOKENS.muted
            tick = pg.InfiniteLine(pos=event.time, angle=90, pen=pg.mkPen(color, width=1), span=TICK_SPAN)
            tick.setToolTip(event.describe())
            self.plot.addItem(tick, ignoreBounds=True)
            self._ticks.append(tick)
        self._pauses = [(span.start, span.end, PAUSE_COLOR) for span in spans
                        if span.kind == PAUSE and SYSTEM in groups]
        self._shade()

    def tick_count(self) -> int:
        return len(self._ticks)

    def _shade(self) -> None:
        self.shade.set_spans(self._gaps + self._pauses)

    def set_window(self, left: float, right: float) -> None:
        self._applying = True
        try:
            self.region.setRegion((left, right))
        finally:
            self._applying = False

    def window(self) -> tuple[float, float]:
        left, right = self.region.getRegion()
        return float(left), float(right)

    def _on_region_changed(self) -> None:
        if not self._applying:
            self.window_changed.emit(*self.window())

    def _on_clicked(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton or event.isAccepted():
            return
        view_box = self.plot.getViewBox()
        if not view_box.sceneBoundingRect().contains(event.scenePos()):
            return
        self.centre_on(float(view_box.mapSceneToView(event.scenePos()).x()))

    def centre_on(self, at: float) -> None:
        """Move the window so that ``at`` is in its middle (kept inside the session)."""
        left, right = self.window()
        half = (right - left) / 2
        low, high = self._limits
        left = min(max(at - half, low), max(low, high - 2 * half))
        self.window_changed.emit(left, left + 2 * half)
