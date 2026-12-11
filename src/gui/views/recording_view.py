import time

from PyQt6.QtCore import QEvent, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QDoubleSpinBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.gui.widgets.signal_plot_panel import DEFAULT_FRAME_RATE, FRAME_RATES, SignalPlotPanel
from src.ui_common import theme
from src.ui_common.icons import icon, set_icon
from src.ui_common.plots import VIEW_GRID, VIEW_STACKED, Y_AUTO, Y_MODE_TEXT
from src.ui_common.widgets.segments import segments, toggle
from src.ui_common.widgets.signal_tree import SignalTree

# The plot views, in the order of their buttons (a button's id is its index).
PLOT_VIEWS = (VIEW_GRID, VIEW_STACKED)

RECENT_LIMIT = 50
FLASH_MS = 350
MARKER_KEYS = range(1, 10)  # markers 1-9 have a key


class MarkerTile(QPushButton):
    """A marker button: number badge, name and the key that sends it."""

    def __init__(self, number: int | None, name: str, key: str, icon_name: str | None = None):
        super().__init__()
        self.number = number
        self.setProperty("role", "tile")
        self.setMinimumHeight(34)
        self.setToolTip(f"{name} (key {key})" if key else name)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(6)
        if icon_name:
            mark = QLabel()
            mark.setPixmap(icon(icon_name, theme.TOKENS.accent).pixmap(16, 16))
            layout.addWidget(mark)
        else:
            badge = theme.label(str(number), "badge")
            badge.setFixedSize(22, 22)
            badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            layout.addWidget(badge)
        self.name_label = QLabel(name)
        self.name_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self.name_label, stretch=1)
        self.key = key
        if key:
            kbd = theme.label(key, "kbd")
            kbd.setFixedHeight(18)
            layout.addWidget(kbd, alignment=Qt.AlignmentFlag.AlignVCenter)
        for child in self.findChildren(QLabel):
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def flash(self) -> None:
        """A short highlight when the marker is sent."""
        self.setProperty("flash", True)
        theme.set_role(self, "tile")
        QTimer.singleShot(FLASH_MS, self._unflash)

    def _unflash(self) -> None:
        self.setProperty("flash", False)
        theme.set_role(self, "tile")


class RecordingView(QWidget):
    """Screen 4: everything around the live plots.

    Left (collapsible, Ctrl+B): the signals grouped by device and stream, the
    marker tiles (keys 1-9; N or the Note tile for a note), a note field and
    the recent markers. Right: banners while a device is reconnecting or the
    recording is paused, the plot settings and the plots (``SignalPlotPanel``,
    not restyled). Pause/Resume and Stop are in the header bar.
    """

    resume_requested = pyqtSignal()
    marker_clicked = pyqtSignal(int)  # emits marker number
    note_started = pyqtSignal()  # the first character of a note: its time
    note_submitted = pyqtSignal(str)
    note_cancelled = pyqtSignal()
    side_panel_toggled = pyqtSignal(bool)
    frame_rate_changed = pyqtSignal(int)
    grid_toggled = pyqtSignal(bool)
    view_changed = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)

        self._is_paused = False
        self._marker_tiles: dict[int, MarkerTile] = {}
        self._marker_shortcuts: list[QShortcut] = []
        self._note_started = False

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        # ── Left: signals, markers, note, recent ────────────────────────────
        self.side_panel = QFrame()
        self.side_panel.setProperty("role", "panel")
        self.side_panel.setFixedWidth(270)
        side = QVBoxLayout(self.side_panel)
        side.setContentsMargins(10, 10, 10, 10)
        side.setSpacing(6)

        self.signals = SignalTree()
        self.signals.selection_changed.connect(self._on_selection_changed)
        self.signals.menu_requested.connect(lambda stream_ids, _key, at: self.y_scale_menu(stream_ids).exec(at))
        side.addWidget(self.signals, stretch=1)

        side.addSpacing(4)
        side.addWidget(theme.section_label("Markers"))
        self._tiles_box = QWidget()
        self._tiles = QGridLayout(self._tiles_box)
        self._tiles.setContentsMargins(0, 0, 0, 0)
        self._tiles.setSpacing(6)
        side.addWidget(self._tiles_box)

        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("Type a note, press Enter (N)")
        self.note_edit.setToolTip("The note gets the time you started typing it")
        self.note_edit.textEdited.connect(self._on_note_edited)
        self.note_edit.returnPressed.connect(self._submit_note)
        self.note_edit.installEventFilter(self)
        side.addWidget(self.note_edit)

        side.addSpacing(4)
        side.addWidget(theme.section_label("Recent"))
        self.recent_list = QListWidget()
        self.recent_list.setObjectName("recentList")
        self.recent_list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.recent_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.recent_list.setFixedHeight(120)
        side.addWidget(self.recent_list)
        root.addWidget(self.side_panel)

        # ── Right: banners, plot settings, plots ─────────────────────────────
        right_panel = QWidget()
        right_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        rp_layout = QVBoxLayout(right_panel)
        rp_layout.setContentsMargins(0, 0, 0, 0)
        rp_layout.setSpacing(8)

        self.reconnect_banner, self.reconnect_label = self._banner("refresh-cw", "warn")
        rp_layout.addWidget(self.reconnect_banner)
        self.paused_banner, self.paused_label = self._banner("pause", "warn")
        self.paused_label.setText("<b>Paused</b>: nothing is saved. The plots keep showing the signals.")
        self.resume_button = QPushButton("Resume")
        self.resume_button.setProperty("role", "primary")
        set_icon(self.resume_button, "play")
        self.resume_button.clicked.connect(self.resume_requested.emit)
        self.paused_banner.layout().addWidget(self.resume_button)
        rp_layout.addWidget(self.paused_banner)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.side_panel_button = QPushButton()
        self.side_panel_button.setProperty("role", "ghost")
        set_icon(self.side_panel_button, "panel-left", size=18)
        self.side_panel_button.setToolTip("Hide or show the signals and markers (Ctrl+B)")
        self.side_panel_button.clicked.connect(self.toggle_side_panel)
        toolbar.addWidget(self.side_panel_button)
        toolbar.addStretch(1)

        self.x_window_spin = QDoubleSpinBox()
        self.x_window_spin.setRange(2.0, 600.0)
        self.x_window_spin.setDecimals(1)
        self.x_window_spin.setSingleStep(1.0)
        self.x_window_spin.setValue(20.0)
        self.x_window_spin.setSuffix(" s")
        self.x_window_spin.setFixedWidth(96)
        self.x_window_spin.setToolTip("How many seconds the plots show")

        self.fps_buttons, fps = segments(self, FRAME_RATES, "{} frames per second: more is smoother and uses more CPU")
        self.fps_buttons.button(DEFAULT_FRAME_RATE).setChecked(True)
        self.view_buttons, views = segments(self, 
            range(len(PLOT_VIEWS)), "", labels=("Grid", "Stacked"), width=64,
            tooltips=("A plot per signal, in columns",
                      "A plot per stream, its channels one under the other, each scaled to its lane"))
        self.view_buttons.button(0).setChecked(True)
        self.column_buttons, columns = segments(self, (1, 2, 3, 4), "{} column(s) of plots (Grid view)")
        self.column_buttons.button(2).setChecked(True)
        self.grid_button = toggle("Time lines", "Light vertical lines at whole seconds", width=84)

        toolbar.addWidget(theme.label("Window", "muted"))
        toolbar.addWidget(self.x_window_spin)
        toolbar.addSpacing(6)
        toolbar.addWidget(theme.label("fps", "muted"))
        toolbar.addLayout(fps)
        toolbar.addSpacing(6)
        toolbar.addWidget(theme.label("View", "muted"))
        toolbar.addLayout(views)
        toolbar.addSpacing(6)
        self.columns_label = theme.label("Columns", "muted")
        toolbar.addWidget(self.columns_label)
        toolbar.addLayout(columns)
        toolbar.addSpacing(6)
        toolbar.addWidget(self.grid_button)
        rp_layout.addLayout(toolbar)

        self.plot_panel = SignalPlotPanel()
        self.plot_panel.set_columns(self.columns())

        self.plot_scroll = QScrollArea()
        self.plot_scroll.setObjectName("plotScroll")
        self.plot_scroll.setWidgetResizable(True)
        self.plot_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.plot_scroll.setWidget(self.plot_panel)
        rp_layout.addWidget(self.plot_scroll, stretch=1)
        root.addWidget(right_panel, stretch=1)

        self.reconnect_banner.hide()
        self.paused_banner.hide()

        # ── Connect plot controls ────────────────────────────────────────────
        self.x_window_spin.valueChanged.connect(self.plot_panel.set_window_seconds)
        self.fps_buttons.idClicked.connect(self._on_frame_rate_clicked)
        self.column_buttons.idClicked.connect(self.plot_panel.set_columns)
        self.view_buttons.idClicked.connect(self._on_view_clicked)
        self.grid_button.toggled.connect(self._on_grid_toggled)

        # ── Keys (only while this screen is shown) ──────────────────────────
        QShortcut(QKeySequence("Ctrl+B"), self, activated=self.toggle_side_panel)
        QShortcut(QKeySequence("N"), self, activated=self.focus_note)
        self.note_tile: MarkerTile | None = None
        self.set_markers([])  # the Note tile

    @staticmethod
    def _banner(icon_name: str, state: str) -> tuple[QFrame, QLabel]:
        banner = QFrame()
        banner.setProperty("role", "banner")
        banner.setProperty("state", state)
        layout = QHBoxLayout(banner)
        layout.setContentsMargins(12, 6, 8, 6)
        layout.setSpacing(10)
        mark = QLabel()
        mark.setPixmap(icon(icon_name, getattr(theme.TOKENS, state)).pixmap(18, 18))
        layout.addWidget(mark)
        text = QLabel()
        text.setWordWrap(True)
        layout.addWidget(text, stretch=1)
        return banner, text

    # ── Public API ────────────────────────────────────────────────────────────

    def columns(self) -> int:
        return self.column_buttons.checkedId()

    def frame_rate(self) -> int:
        return self.fps_buttons.checkedId()

    def set_frame_rate(self, frames_per_second: int) -> None:
        """Choose the frame rate (one of FRAME_RATES; anything else: the default)."""
        if frames_per_second not in FRAME_RATES:
            frames_per_second = DEFAULT_FRAME_RATE
        self.fps_buttons.button(frames_per_second).setChecked(True)
        self.plot_panel.set_frame_rate(frames_per_second)

    def plot_view(self) -> str:
        return PLOT_VIEWS[self.view_buttons.checkedId()]

    def set_plot_view(self, view: str) -> None:
        """Show the plots as a grid or stacked (restored from the remembered setting: no event)."""
        index = PLOT_VIEWS.index(view) if view in PLOT_VIEWS else 0
        self.view_buttons.button(index).setChecked(True)
        self._apply_view(PLOT_VIEWS[index])

    def _on_view_clicked(self, index: int) -> None:
        self._apply_view(PLOT_VIEWS[index])
        self.view_changed.emit(PLOT_VIEWS[index])

    def _apply_view(self, view: str) -> None:
        self.plot_panel.set_view(view)
        grid = view == VIEW_GRID
        self.columns_label.setEnabled(grid)  # columns are for the grid
        for button in self.column_buttons.buttons():
            button.setEnabled(grid)

    def set_grid(self, shown: bool) -> None:
        self.grid_button.blockSignals(True)
        self.grid_button.setChecked(shown)
        self.grid_button.blockSignals(False)
        self.plot_panel.set_grid(shown)

    def _on_frame_rate_clicked(self, frames_per_second: int) -> None:
        self.plot_panel.set_frame_rate(frames_per_second)
        self.frame_rate_changed.emit(frames_per_second)

    def _on_grid_toggled(self, shown: bool) -> None:
        self.plot_panel.set_grid(shown)
        self.grid_toggled.emit(shown)

    def y_scale_menu(self, stream_ids: list[str]) -> QMenu:
        """Y scale of these streams' plots: Auto, Symmetric around zero, Fixed at the current range."""
        menu = QMenu(self)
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

    def set_markers(self, markers: list) -> None:
        """The marker tiles (and keys 1-9) from a list of MarkerConfig objects, then Note."""
        for tile in list(self._marker_tiles.values()) + [getattr(self, "note_tile", None)]:
            if tile is not None:
                self._tiles.removeWidget(tile)
                tile.hide()
                tile.deleteLater()
        for shortcut in self._marker_shortcuts:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._marker_tiles = {}
        self._marker_shortcuts = []
        for index, marker in enumerate(markers):
            key = str(marker.number) if marker.number in MARKER_KEYS else ""
            tile = MarkerTile(marker.number, marker.name, key)
            tile.clicked.connect(lambda _=False, n=marker.number: self.send_marker(n))
            self._tiles.addWidget(tile, index // 2, index % 2)
            self._marker_tiles[marker.number] = tile
            if key and len([m for m in markers if m.number == marker.number]) == 1:
                shortcut = QShortcut(QKeySequence(key), self, activated=lambda n=marker.number: self.send_marker(n))
                self._marker_shortcuts.append(shortcut)
        self.note_tile = MarkerTile(None, "Note", "N", icon_name="message-square")
        self.note_tile.clicked.connect(self.focus_note)
        position = len(markers)
        self._tiles.addWidget(self.note_tile, position // 2, position % 2)

    def marker_tile(self, number: int) -> MarkerTile | None:
        return self._marker_tiles.get(number)

    def send_marker(self, number: int) -> None:
        """A marker tile was clicked or its key pressed."""
        tile = self._marker_tiles.get(number)
        if tile is not None:
            tile.flash()
        self.marker_clicked.emit(number)

    def add_recent(self, text: str, when: float | None = None) -> None:
        """Put a marker or note at the top of the recent list (with its wall-clock time)."""
        stamp = time.strftime("%H:%M:%S", time.localtime(when if when is not None else time.time()))
        self.recent_list.insertItem(0, f"{stamp}   {text}")
        while self.recent_list.count() > RECENT_LIMIT:
            self.recent_list.takeItem(self.recent_list.count() - 1)

    def recent(self) -> list[str]:
        return [self.recent_list.item(i).text() for i in range(self.recent_list.count())]

    def clear_recent(self) -> None:
        self.recent_list.clear()

    def set_pause_state(self, paused: bool) -> None:
        self._is_paused = paused
        self.plot_panel.set_paused(paused)
        self.paused_banner.setVisible(paused)

    def set_recording_stats(self, stats: dict) -> None:
        if not stats.get("is_recording", False):
            self._is_paused = False
            self.plot_panel.set_paused(False)
            self.paused_banner.hide()
            return
        self.set_pause_state(bool(stats.get("is_paused", False)))

    def set_signal_keys(self, signal_keys: list[str]) -> None:
        """The signals as a tree: device › stream › signal (keys are ``device:stream:signal``), all shown."""
        self.signals.set_signal_keys(signal_keys)
        self.plot_panel.configure_signals(signal_keys)
        self.plot_panel.set_selected_signals(signal_keys)

    def _on_selection_changed(self, signal_keys: list[str]) -> None:
        self.plot_panel.set_selected_signals(signal_keys)

    def signal_count(self) -> int:
        return self.signals.signal_count()

    def ingest_samples(self, samples: list[tuple[float, dict[str, float]]]) -> None:
        self.plot_panel.append_batch(samples)

    def ingest_device_rows(self, rows: list[list[float]], signal_keys: list[str]) -> None:
        self.plot_panel.append_device_rows(rows, signal_keys)

    def update_device_status(self, devices: list[dict], health: dict[str, bool]) -> None:
        return

    def show_reconnecting(self, devices: list[tuple[str, int | None, str]], others_recording: bool) -> None:
        """The reconnect banner: (device, attempt or None, time its data stopped) per device."""
        if not devices:
            self.reconnect_banner.hide()
            self.reconnect_label.setText("")
            return
        parts = []
        for name, attempt, since in devices:
            details = ", ".join(part for part in (f"attempt {attempt}" if attempt else "", f"no data since {since}") if part)
            parts.append(f"<b>{name}</b> ({details})")
        text = "Reconnecting " + ", ".join(parts) + "."
        if others_recording:
            text += " The other devices keep recording."
        self.reconnect_label.setText(text)
        self.reconnect_banner.show()

    def set_side_panel_visible(self, visible: bool) -> None:
        self.side_panel.setVisible(visible)
        self.side_panel_button.setToolTip(
            ("Hide" if visible else "Show") + " the signals and markers (Ctrl+B)")

    def toggle_side_panel(self) -> None:
        visible = self.side_panel.isHidden()  # its own setting, also while the window is hidden
        self.set_side_panel_visible(visible)
        self.side_panel_toggled.emit(visible)

    # ── Notes ──────────────────────────────────────────────────────────────

    def focus_note(self) -> None:
        if self.side_panel.isHidden():
            self.set_side_panel_visible(True)
            self.side_panel_toggled.emit(True)
        self.note_edit.setFocus()

    def _on_note_edited(self, text: str) -> None:
        if text and not self._note_started:
            self._note_started = True
            self.note_started.emit()
        elif not text and self._note_started:
            self._note_started = False
            self.note_cancelled.emit()

    def _submit_note(self) -> None:
        text = self.note_edit.text().strip()
        if not text:
            return
        self.note_submitted.emit(text)
        self.note_edit.clear()
        self._note_started = False

    def eventFilter(self, watched, event) -> bool:
        if watched is self.note_edit and event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            if self.note_edit.text():
                self.note_edit.clear()
                self._on_note_edited("")
            self.signals.tree.setFocus()  # the marker keys work again
            return True
        return super().eventFilter(watched, event)
