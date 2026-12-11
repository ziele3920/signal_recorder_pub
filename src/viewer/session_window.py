"""The window of one open recording: its signals (left), the plots and the whole session under them.

The header names the session (preset, when, length, format); a banner lists
what the reader found missing or odd (``Session.problems``) and streams that
could not be read. Every signal stream is read in the background as soon as
the window opens (``StreamLoader``; the streams with ticked signals first),
with a progress strip over the plots. The tree starts with the signals ticked
last time (``Selections``) and remembers every change; right click: Y scale of
a stream, "Show in overview" for a signal.

The plots (``ReviewPlotPanel``) show one time window, chosen with the window
length, the overview bar under the plots (``OverviewBar``), the mouse over the
plots (wheel zooms, drag moves), the arrows (◀ ▶, keys Left / Right a quarter
window, Page Up / Page Down a whole one, Home / End, + / - zoom) and "Whole
recording".

Events and notes: the "Events" switch shows or hides them all, its menu picks
the groups (markers, notes, the recorder's own: pauses, stalls, slow rates,
reconnects); they are drawn on the plots and the overview and listed under
the signals (``EventList``: a click centres the window on that moment).

The view, columns, time lines, events shown and window length are remembered
(``UiState``) for the next session. Closing the window stops the loading and
goes back to the start window (``closed``).
"""
from __future__ import annotations

import html

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenu,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from src.recording_io import MARKER, NOTE, SYSTEM, SessionReader, StreamData
from src.ui_common import theme
from src.ui_common.formatting import format_length, format_when
from src.ui_common.icons import icon, set_icon
from src.ui_common.plots import VIEW_GRID, VIEW_STACKED, Y_AUTO, Y_MODE_TEXT, stream_of
from src.ui_common.widgets.segments import segments, toggle
from src.ui_common.ui_state import UiState
from src.ui_common.widgets.signal_tree import SignalTree
from src.viewer.event_list import EventList
from src.viewer.loader import StreamLoader
from src.viewer.overview import OverviewBar
from src.viewer.plot_panel import MIN_WINDOW_S, ReviewPlotPanel
from src.viewer.selections import Selections, default_selection
from src.viewer.time_axis import format_elapsed

APP_NAME = "Signal Viewer"
# The plot views, in the order of their buttons (a button's id is its index).
PLOT_VIEWS = (VIEW_GRID, VIEW_STACKED)
# The window when a session opens (s; the whole session if shorter).
DEFAULT_WINDOW_S = 30.0
# Left / Right move the window by this part of it; + / - zoom by this factor.
STEP_PART = 0.25
ZOOM_FACTOR = 2.0
# The event groups in the Events menu: (group, its name, the remembered flag).
EVENT_GROUP_ITEMS = ((MARKER, "Markers", "events_markers"), (NOTE, "Notes", "events_notes"),
                     (SYSTEM, "Recorder events (pauses, stalls, slow rates, reconnects)", "events_system"))


def session_summary(reader: SessionReader) -> str:
    """E.g. ``28 Oct 2026, 12:27 · 20 min 0 s · 2 devices · Signal Recorder CSV (session v1)``."""
    session = reader.session
    parts = []
    if session.started_at is not None:
        parts.append(format_when(session.started_at))
    if session.end_time is not None:
        parts.append(format_length(session.end_time - session.start_time))
    count = len(session.devices)
    parts.append(f"{count} device" if count == 1 else f"{count} devices")
    parts.append(session.format)
    return " · ".join(parts)


class SessionWindow(QMainWindow):
    closed = pyqtSignal()
    stream_loaded = pyqtSignal(str)  # its samples are in ``data``

    def __init__(self, reader: SessionReader, selections: Selections | None = None,
                 ui_state: UiState | None = None, parent=None):
        super().__init__(parent)
        self.reader = reader
        self.selections = selections
        self.ui_state = ui_state
        session = reader.session
        self.data: dict[str, StreamData] = {}
        self._problems = list(session.problems)
        self._to_load = [stream.id for stream in session.streams()]
        self._loading = False  # until the loader's finished() is handled
        self._limits = session.time_range()
        self._overview_choice = ""  # a signal chosen for the overview ("": the first ticked)
        name = session.title or session.id
        self.setWindowTitle(f"{name} — {APP_NAME}")
        self.resize(1500, 900)

        central = QWidget()
        root = QVBoxLayout(central)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        head = QVBoxLayout()
        head.setSpacing(0)
        self.title_label = theme.label(name, "title")
        self.title_label.setToolTip(f"{session.id} in {session.folder}")
        self.summary_label = theme.label(session_summary(reader), "muted")
        head.addWidget(self.title_label)
        head.addWidget(self.summary_label)
        root.addLayout(head)

        self.problems_banner = QFrame()
        self.problems_banner.setProperty("role", "banner")
        banner = QHBoxLayout(self.problems_banner)
        banner.setContentsMargins(12, 6, 8, 6)
        banner.setSpacing(10)
        mark = QLabel()
        mark.setPixmap(icon("triangle-alert", theme.TOKENS.warn).pixmap(18, 18))
        banner.addWidget(mark, alignment=Qt.AlignmentFlag.AlignTop)
        self.problems_label = QLabel()
        self.problems_label.setTextFormat(Qt.TextFormat.RichText)
        self.problems_label.setWordWrap(True)
        banner.addWidget(self.problems_label, stretch=1)
        root.addWidget(self.problems_banner)
        self._show_problems()

        body = QHBoxLayout()
        body.setSpacing(10)
        self.side_panel = QFrame()
        self.side_panel.setProperty("role", "panel")
        self.side_panel.setFixedWidth(290)
        side = QVBoxLayout(self.side_panel)
        side.setContentsMargins(10, 10, 10, 10)
        self.signals = SignalTree()
        ticked = self.selections.for_session(session) if self.selections else default_selection(session)
        self.signals.set_signal_keys(session.signal_keys(), checked=ticked)
        self.signals.selection_changed.connect(self._on_selection_changed)
        self.signals.menu_requested.connect(lambda streams, key, at: self.signal_menu(streams, key).exec(at))
        side.addWidget(self.signals, stretch=3)
        side.addSpacing(6)
        self.event_list = EventList()
        self.event_list.event_activated.connect(self.centre_on)
        side.addWidget(self.event_list, stretch=2)
        body.addWidget(self.side_panel)

        right = QVBoxLayout()
        right.setSpacing(8)
        right.addLayout(self._make_toolbar())

        self.loading_strip = QFrame()
        strip = QHBoxLayout(self.loading_strip)
        strip.setContentsMargins(2, 0, 2, 0)
        strip.setSpacing(10)
        self.loading_label = theme.label("", "muted")
        self.loading_bar = QProgressBar()
        self.loading_bar.setRange(0, 1000)
        self.loading_bar.setTextVisible(False)
        strip.addWidget(self.loading_label)
        strip.addWidget(self.loading_bar, stretch=1)
        right.addWidget(self.loading_strip)

        self.plot_area = QWidget()
        self.plot_area.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # the window keys work over the plots
        area = QVBoxLayout(self.plot_area)
        area.setContentsMargins(0, 0, 0, 0)
        area.setSpacing(6)
        self.plot_panel = ReviewPlotPanel()
        units = {stream.signal_key(c): c.unit for stream in session.streams() for c in stream.channels}
        self.plot_panel.set_session(session.start_time, self._limits, session.signal_keys(), units,
                                    session.unix_offset)
        self.plot_panel.window_changed.connect(self.set_window)
        self.plot_scroll = QScrollArea()
        self.plot_scroll.setObjectName("plotScroll")
        self.plot_scroll.setWidgetResizable(True)
        self.plot_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.plot_scroll.setWidget(self.plot_panel)
        area.addWidget(self.plot_scroll, stretch=1)
        self.overview = OverviewBar()
        self.overview.set_session(session.start_time, self._limits)
        self.overview.window_changed.connect(self.set_window)
        area.addWidget(self.overview)
        right.addWidget(self.plot_area, stretch=1)
        body.addLayout(right, stretch=1)
        root.addLayout(body, stretch=1)
        self.setCentralWidget(central)
        self._make_keys()

        self.plot_panel.set_selected_signals(ticked)
        self.plot_panel.set_events(session.events, session.spans)
        self._restore_settings()
        self._apply_event_groups()
        low, high = self._limits
        self.set_window(low, min(high, low + self._remembered_window_length()))
        self._update_overview()

        self.loader = StreamLoader(reader, self)
        self.loader.progress.connect(self._on_progress)
        self.loader.loaded.connect(self._on_loaded)
        self.loader.failed.connect(self._on_failed)
        self.loader.finished.connect(self._on_finished)
        self._start_loading(ticked)

    # ── toolbar and keys ──────────────────────────────────────────────────

    def _make_toolbar(self) -> QHBoxLayout:
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.side_panel_button = QPushButton()
        self.side_panel_button.setProperty("role", "ghost")
        set_icon(self.side_panel_button, "panel-left", size=18)
        self.side_panel_button.setToolTip("Hide or show the signals (Ctrl+B)")
        self.side_panel_button.clicked.connect(self.toggle_side_panel)
        toolbar.addWidget(self.side_panel_button)

        self.back_button = QPushButton()
        set_icon(self.back_button, "chevron-left")
        self.back_button.setToolTip("Earlier: a quarter window (Left), a whole window (Page Up)")
        self.back_button.clicked.connect(lambda: self.step(-STEP_PART))
        self.forward_button = QPushButton()
        set_icon(self.forward_button, "chevron-right")
        self.forward_button.setToolTip("Later: a quarter window (Right), a whole window (Page Down)")
        self.forward_button.clicked.connect(lambda: self.step(STEP_PART))
        self.position_label = theme.tabular(theme.label("", "muted"))
        self.position_label.setMinimumWidth(170)
        self.whole_button = QPushButton("Whole recording")
        set_icon(self.whole_button, "maximize-2")
        self.whole_button.setToolTip("Show the whole recording (Home, End: its start, its end)")
        self.whole_button.clicked.connect(self.show_whole)
        for widget in (self.back_button, self.forward_button):
            widget.setFixedWidth(34)
        toolbar.addWidget(self.back_button)
        toolbar.addWidget(self.forward_button)
        toolbar.addWidget(self.position_label)
        toolbar.addStretch(1)

        self.window_spin = QDoubleSpinBox()
        low, high = self._limits
        self.window_spin.setRange(MIN_WINDOW_S * 10, max(1.0, high - low))
        self.window_spin.setDecimals(1)
        self.window_spin.setSingleStep(5.0)
        self.window_spin.setSuffix(" s")
        self.window_spin.setFixedWidth(104)
        self.window_spin.setToolTip("How many seconds the plots show (+ / - zoom)")
        self.window_spin.valueChanged.connect(self._on_window_length)

        self.view_buttons, views = segments(
            self, range(len(PLOT_VIEWS)), labels=("Grid", "Stacked"), width=64,
            tooltips=("A plot per signal, in columns",
                      "A plot per stream, its channels one under the other, each scaled to its lane"))
        self.view_buttons.button(0).setChecked(True)
        self.view_buttons.idClicked.connect(lambda index: self.set_plot_view(PLOT_VIEWS[index]))
        self.column_buttons, columns = segments(self, (1, 2, 3, 4), "{} column(s) of plots (Grid view)")
        self.column_buttons.button(2).setChecked(True)
        self.column_buttons.idClicked.connect(self.plot_panel_columns)
        self.grid_button = toggle("Time lines", "Light vertical lines at round times", width=84)
        self.grid_button.toggled.connect(self._on_grid_toggled)

        self.events_button = toggle("Events", "Show or hide the markers, notes and recorder events", width=70)
        self.events_button.setProperty("position", "first")
        self.events_button.toggled.connect(self._on_events_toggled)
        self.event_groups_button = QPushButton()
        self.event_groups_button.setProperty("role", "segment")
        self.event_groups_button.setProperty("position", "last")
        self.event_groups_button.setFixedWidth(26)
        set_icon(self.event_groups_button, "chevron-down", size=14)
        self.event_groups_button.setToolTip("Which events to show")
        self.event_groups_menu = QMenu(self)
        self.event_group_actions = {}
        for group, text, _flag in EVENT_GROUP_ITEMS:
            action = self.event_groups_menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(True)
            action.toggled.connect(self._on_event_group_toggled)
            self.event_group_actions[group] = action
        self.event_groups_button.clicked.connect(self._show_event_groups_menu)

        toolbar.addWidget(self.whole_button)
        toolbar.addSpacing(6)
        toolbar.addWidget(theme.label("Window", "muted"))
        toolbar.addWidget(self.window_spin)
        toolbar.addSpacing(6)
        toolbar.addWidget(theme.label("View", "muted"))
        toolbar.addLayout(views)
        toolbar.addSpacing(6)
        self.columns_label = theme.label("Columns", "muted")
        toolbar.addWidget(self.columns_label)
        toolbar.addLayout(columns)
        toolbar.addSpacing(6)
        toolbar.addWidget(self.grid_button)
        toolbar.addSpacing(6)
        events = QHBoxLayout()
        events.setSpacing(0)
        events.addWidget(self.events_button)
        events.addWidget(self.event_groups_button)
        toolbar.addLayout(events)
        return toolbar

    def _make_keys(self) -> None:
        QShortcut(QKeySequence("Ctrl+B"), self, activated=self.toggle_side_panel)
        keys = {
            "Left": lambda: self.step(-STEP_PART), "Right": lambda: self.step(STEP_PART),
            "PgUp": lambda: self.step(-1.0), "PgDown": lambda: self.step(1.0),
            "Home": lambda: self.go_to(self._limits[0]), "End": lambda: self.go_to(self._limits[1], at_end=True),
            "+": lambda: self.zoom(1 / ZOOM_FACTOR), "=": lambda: self.zoom(1 / ZOOM_FACTOR),
            "-": lambda: self.zoom(ZOOM_FACTOR),
        }
        for key, action in keys.items():
            shortcut = QShortcut(QKeySequence(key), self.plot_area, activated=action)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)

    def plot_panel_columns(self, columns: int) -> None:
        self.column_buttons.button(columns).setChecked(True)
        self.plot_panel.set_columns(columns)
        self._remember("number", "plot_columns", columns)

    def set_plot_view(self, view: str) -> None:
        index = PLOT_VIEWS.index(view) if view in PLOT_VIEWS else 0
        self.view_buttons.button(index).setChecked(True)
        self.plot_panel.set_view(PLOT_VIEWS[index])
        grid = PLOT_VIEWS[index] == VIEW_GRID
        self.columns_label.setEnabled(grid)
        for button in self.column_buttons.buttons():
            button.setEnabled(grid)
        self._remember("text", "plot_view", PLOT_VIEWS[index])

    def _on_grid_toggled(self, shown: bool) -> None:
        self.plot_panel.set_grid(shown)
        self._remember("flag", "plot_grid", shown)

    # ── events ────────────────────────────────────────────────────────────

    def shown_event_groups(self) -> set[str]:
        """The groups drawn and listed: none while the Events switch is off."""
        if not self.events_button.isChecked():
            return set()
        return {group for group, action in self.event_group_actions.items() if action.isChecked()}

    def _apply_event_groups(self) -> None:
        groups = self.shown_event_groups()
        session = self.reader.session
        self.plot_panel.set_event_groups(groups)
        self.overview.set_events(list(session.events), list(session.spans), groups)
        self.event_list.set_events(list(session.events), session.start_time, groups)

    def _on_events_toggled(self, shown: bool) -> None:
        self.event_groups_button.setEnabled(shown)
        self._apply_event_groups()
        self._remember("flag", "events_shown", shown)

    def _on_event_group_toggled(self, _checked: bool = False) -> None:
        self._apply_event_groups()
        for group, _text, flag in EVENT_GROUP_ITEMS:
            self._remember("flag", flag, self.event_group_actions[group].isChecked())

    def _show_event_groups_menu(self) -> None:
        self.event_groups_menu.exec(self.event_groups_button.mapToGlobal(self.event_groups_button.rect().bottomLeft()))

    def centre_on(self, at: float) -> None:
        """Move the window (same length) so that ``at`` is in its middle."""
        left, right = self.window()
        half = (right - left) / 2
        self.set_window(at - half, at + half)

    def _remember(self, kind: str, key: str, value) -> None:
        if self.ui_state is not None:
            getattr(self.ui_state, f"set_{kind}")(key, value)

    def _restore_settings(self) -> None:
        if self.ui_state is None:
            return
        self.set_plot_view(self.ui_state.text("plot_view", VIEW_GRID))
        columns = self.ui_state.number("plot_columns", 2)
        self.plot_panel_columns(columns if columns in (1, 2, 3, 4) else 2)
        self.grid_button.setChecked(self.ui_state.flag("plot_grid", True))
        for group, _text, flag in EVENT_GROUP_ITEMS:
            action = self.event_group_actions[group]
            action.blockSignals(True)
            action.setChecked(self.ui_state.flag(flag, True))
            action.blockSignals(False)
        self.events_button.blockSignals(True)
        self.events_button.setChecked(self.ui_state.flag("events_shown", True))
        self.events_button.blockSignals(False)
        self.event_groups_button.setEnabled(self.events_button.isChecked())

    def _remembered_window_length(self) -> float:
        try:
            length = float(self.ui_state.text("window_s", "")) if self.ui_state is not None else DEFAULT_WINDOW_S
        except ValueError:
            length = DEFAULT_WINDOW_S
        return length if length > 0 else DEFAULT_WINDOW_S

    def toggle_side_panel(self) -> None:
        self.side_panel.setVisible(self.side_panel.isHidden())

    # ── the time window ───────────────────────────────────────────────────

    def window(self) -> tuple[float, float]:
        return self.plot_panel.window()

    def set_window(self, left: float, right: float) -> None:
        """Show ``left``..``right`` (kept inside the recording, at least ``MIN_WINDOW_S``) everywhere."""
        low, high = self._limits
        length = min(max(right - left, MIN_WINDOW_S), high - low)
        left = min(max(left, low), high - length)
        right = left + length
        self.plot_panel.set_window(left, right)
        self.overview.set_window(left, right)
        self.window_spin.blockSignals(True)
        self.window_spin.setValue(length)
        self.window_spin.blockSignals(False)
        start = self.reader.session.start_time
        step = 0.1 if length < 10 else 1.0
        self.position_label.setText(
            f"{format_elapsed(left - start, step)} – {format_elapsed(right - start, step)}"
            f" of {format_elapsed(high - start)}")
        self.back_button.setEnabled(left > low)
        self.forward_button.setEnabled(right < high)

    def step(self, part: float) -> None:
        """Move the window by ``part`` of its length (negative: earlier)."""
        left, right = self.window()
        shift = (right - left) * part
        self.set_window(left + shift, right + shift)

    def zoom(self, factor: float) -> None:
        """Make the window ``factor`` times as long, around its middle."""
        left, right = self.window()
        middle, half = (left + right) / 2, (right - left) * factor / 2
        self.set_window(middle - half, middle + half)

    def go_to(self, at: float, at_end: bool = False) -> None:
        left, right = self.window()
        length = right - left
        self.set_window(at - length if at_end else at, at if at_end else at + length)

    def show_whole(self) -> None:
        self.set_window(*self._limits)

    def _on_window_length(self, length: float) -> None:
        left, right = self.window()
        middle = (left + right) / 2
        self.set_window(middle - length / 2, middle + length / 2)

    def closeEvent(self, event) -> None:
        self.loader.stop()  # before the reader is closed
        left, right = self.window()
        self._remember("text", "window_s", f"{right - left:g}")
        super().closeEvent(event)
        self.closed.emit()

    # ── loading ───────────────────────────────────────────────────────────

    def _start_loading(self, ticked: list[str]) -> None:
        """Every signal stream, those with ticked signals first."""
        wanted = {key.rsplit(":", 1)[0] for key in ticked}
        order = [s for s in self._to_load if s in wanted] + [s for s in self._to_load if s not in wanted]
        self._to_load = order
        if not order:
            self.loading_strip.hide()
            return
        self._on_progress(order[0], 0.0)
        self._loading = True
        self.loader.start(order)

    def _on_progress(self, stream_id: str, fraction: float) -> None:
        index = self._to_load.index(stream_id) if stream_id in self._to_load else 0
        count = len(self._to_load)
        device, stream = stream_id.split(":", 1)
        self.loading_label.setText(f"Reading {device} › {stream} ({index + 1} of {count})")
        self.loading_bar.setValue(int(1000 * (index + max(0.0, min(1.0, fraction))) / count))

    def _on_loaded(self, stream_id: str, data: StreamData) -> None:
        self.data[stream_id] = data
        self.plot_panel.set_stream_data(stream_id, data, self.reader.session.stream(stream_id).signal_keys())
        if stream_of(self.overview_signal()) == stream_id:
            self._update_overview()
        self.stream_loaded.emit(stream_id)

    def _on_failed(self, stream_id: str, message: str) -> None:
        self._problems.append(message)
        self._show_problems()

    def _on_finished(self) -> None:
        self._loading = False
        self.loading_strip.hide()

    def is_loading(self) -> bool:
        """Streams are still being read (every ``loaded``/``failed`` of them handled once False)."""
        return self._loading

    def _show_problems(self) -> None:
        self.problems_label.setText("<br>".join(html.escape(problem) for problem in self._problems))
        self.problems_banner.setVisible(bool(self._problems))

    # ── signals ───────────────────────────────────────────────────────────

    def _on_selection_changed(self, keys: list[str]) -> None:
        if self.selections is not None:
            self.selections.remember(self.reader.session, keys)
        self.plot_panel.set_selected_signals(keys)
        self._update_overview()

    def signal_menu(self, stream_ids: list[str], signal_key: str = "") -> QMenu:
        """Right click in the tree: "Show in overview" for a signal, the Y scale of its streams."""
        menu = QMenu(self)
        if signal_key:
            action = menu.addAction("Show in overview")
            action.setCheckable(True)
            action.setChecked(signal_key == self.overview_signal())
            action.triggered.connect(lambda _=False: self.show_in_overview(signal_key))
        menu.addSection("Y scale")
        current = self.plot_panel.y_mode(stream_ids[0]) if stream_ids else Y_AUTO
        for mode, text in Y_MODE_TEXT.items():
            action = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(mode == current)
            action.triggered.connect(lambda _=False, m=mode: self._set_y_mode(stream_ids, m))
        return menu

    def _set_y_mode(self, stream_ids: list[str], mode: str) -> None:
        for stream_id in stream_ids:
            self.plot_panel.set_y_mode(stream_id, mode)

    def overview_signal(self) -> str:
        """The signal the overview draws: the one chosen, else the first ticked, else the first."""
        keys = self.reader.session.signal_keys()
        if self._overview_choice in keys:
            return self._overview_choice
        ticked = self.signals.checked_keys()
        return ticked[0] if ticked else (keys[0] if keys else "")

    def show_in_overview(self, signal_key: str) -> None:
        self._overview_choice = signal_key
        self._update_overview()

    def _update_overview(self) -> None:
        key = self.overview_signal()
        if not key:
            self.overview.set_signal("", None, None)
            return
        stream_id = stream_of(key)
        data = self.data.get(stream_id)
        stream = self.reader.session.stream(stream_id)
        column = stream.signal_keys().index(key)
        devices = [device.name for device in self.reader.session.devices]
        siblings = [k for k in self.reader.session.signal_keys() if k.split(":", 1)[0] == stream.device]
        colour = (devices.index(stream.device), siblings.index(key))
        if data is None:
            self.overview.set_signal(key, None, None)
        else:
            self.overview.set_signal(key, data.times, data.values[:, column], colour, self.plot_panel.gaps(stream_id))

