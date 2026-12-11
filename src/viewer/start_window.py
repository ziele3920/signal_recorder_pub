"""The viewer's first, small window: open a recording, or one of the recent ones.

"Open recording…" (Ctrl+O) picks any file of a session; a file dropped on the
window opens it too. The recent list shows when each session was recorded, its
preset, length, devices and folder; a session whose file is gone is greyed out.
Double click or Enter opens an entry; its menu (right click) opens its folder or
removes it from the list (also Delete). The window only asks: ``ViewerApp``
opens the session.
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QEvent, QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.ui_common import theme
from src.ui_common.formatting import format_length, format_when
from src.ui_common.icons import icon, set_icon
from src.ui_common.widgets.chips import chip
from src.viewer.recent_sessions import RecentSession

PATH_ROLE = Qt.ItemDataRole.UserRole
APP_NAME = "Signal Viewer"
FILE_FILTER = "Recordings (recording_* *.xdf *.h5 *.snirf);;All files (*)"
# Device chips shown per entry (the rest as "+N").
MAX_DEVICE_CHIPS = 4


class RecentRow(QWidget):
    """One recent session: when and how long, its preset and devices, its folder."""

    def __init__(self, entry: RecentSession, exists: bool):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 7, 10, 7)
        layout.setSpacing(3)

        top = QHBoxLayout()
        top.setSpacing(8)
        started = entry.started
        self.title_label = theme.label(format_when(started) if started else entry.id, "row-title")
        if not exists:
            self.title_label.setProperty("state", "off")
        top.addWidget(self.title_label)
        if entry.title:
            top.addWidget(theme.label(entry.title, "caption"))
        top.addStretch(1)
        if not exists:
            missing = theme.label("Not found", "pill")
            missing.setProperty("state", "warn")
            top.addWidget(missing)
        elif entry.duration_s is not None:
            top.addWidget(theme.tabular(theme.label(format_length(entry.duration_s), "caption")))
        layout.addLayout(top)

        devices = QHBoxLayout()
        devices.setSpacing(4)
        for name in entry.devices[:MAX_DEVICE_CHIPS]:
            devices.addWidget(chip(name, None if exists else "off"))
        if len(entry.devices) > MAX_DEVICE_CHIPS:
            devices.addWidget(chip(f"+{len(entry.devices) - MAX_DEVICE_CHIPS}", "off"))
        devices.addStretch(1)
        layout.addLayout(devices)

        self.folder_label = theme.label(str(entry.folder), "caption")
        self.folder_label.setToolTip(entry.path)
        self.folder_label.setMinimumWidth(1)  # long paths are cut, not widening the window
        layout.addWidget(self.folder_label)


class StartWindow(QWidget):
    open_requested = pyqtSignal(str)  # a file of a session
    remove_requested = pyqtSignal(str)  # a recent entry's path

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(APP_NAME)
        self.resize(720, 600)
        self.setAcceptDrops(True)
        self.start_folder = ""  # where the file dialog starts
        self._entries: dict[str, RecentSession] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 22)
        root.setSpacing(14)

        head = QHBoxLayout()
        head.setSpacing(12)
        mark = QLabel()
        mark.setPixmap(self.windowIcon().pixmap(QSize(40, 40)))
        head.addWidget(mark)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        texts.addWidget(theme.label(APP_NAME, "title"))
        texts.addWidget(theme.label("Look at the signals, markers and notes of a recording.", "muted"))
        head.addLayout(texts, stretch=1)
        root.addLayout(head)

        self.drop_zone = QFrame()
        self.drop_zone.setProperty("role", "dropzone")
        zone = QHBoxLayout(self.drop_zone)
        zone.setContentsMargins(16, 14, 16, 14)
        zone.setSpacing(12)
        self.open_button = QPushButton("Open recording…")
        self.open_button.setProperty("role", "primary")
        self.open_button.setProperty("large", True)
        set_icon(self.open_button, "folder-open")
        self.open_button.setToolTip("Choose any file of a recording: a CSV, its session file or its markers (Ctrl+O)")
        self.open_button.clicked.connect(self.browse)
        zone.addWidget(self.open_button)
        zone.addWidget(theme.label("or drop any file of a recording here", "muted"), stretch=1)
        root.addWidget(self.drop_zone)

        recent = QFrame()
        recent.setProperty("role", "panel")
        recent_layout = QVBoxLayout(recent)
        recent_layout.setContentsMargins(10, 10, 10, 10)
        recent_layout.setSpacing(6)
        recent_layout.addWidget(theme.section_label("Recent"))
        self.recent_list = QListWidget()
        self.recent_list.setObjectName("sessionList")
        self.recent_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.recent_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.recent_list.itemActivated.connect(self._open_item)  # double click or Enter
        self.recent_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.recent_list.customContextMenuRequested.connect(self._show_menu)
        self.recent_list.installEventFilter(self)
        recent_layout.addWidget(self.recent_list, stretch=1)
        self.empty_label = theme.label("Recordings you open are listed here.", "muted")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        recent_layout.addWidget(self.empty_label, stretch=1)
        root.addWidget(recent, stretch=1)

        QShortcut(QKeySequence.StandardKey.Open, self, activated=self.browse)

    # ── recent sessions ───────────────────────────────────────────────────

    def set_recent(self, entries: list[RecentSession]) -> None:
        self._entries = {entry.path: entry for entry in entries}
        self.recent_list.clear()
        for entry in entries:
            item = QListWidgetItem()
            item.setData(PATH_ROLE, entry.path)
            row = RecentRow(entry, entry.exists())
            item.setSizeHint(row.sizeHint())
            item.setToolTip(entry.path)
            self.recent_list.addItem(item)
            self.recent_list.setItemWidget(item, row)
        self.recent_list.setVisible(bool(entries))
        self.empty_label.setVisible(not entries)
        if entries:
            self.recent_list.setCurrentRow(0)

    def recent_paths(self) -> list[str]:
        return [self.recent_list.item(i).data(PATH_ROLE) for i in range(self.recent_list.count())]

    def row(self, index: int) -> RecentRow:
        return self.recent_list.itemWidget(self.recent_list.item(index))

    def _open_item(self, item: QListWidgetItem) -> None:
        self.open_requested.emit(item.data(PATH_ROLE))

    def _show_menu(self, position) -> None:
        item = self.recent_list.itemAt(position)
        if item is not None:
            self.entry_menu(item.data(PATH_ROLE)).exec(self.recent_list.viewport().mapToGlobal(position))

    def entry_menu(self, path: str) -> QMenu:
        menu = QMenu(self)
        menu.addAction(icon("play"), "Open", lambda: self.open_requested.emit(path))
        folder = menu.addAction(icon("folder-open"), "Open folder",
                                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).parent))))
        folder.setEnabled(Path(path).parent.is_dir())
        menu.addSeparator()
        menu.addAction(icon("x"), "Remove from list", lambda: self.remove_requested.emit(path))
        return menu

    def eventFilter(self, watched, event) -> bool:
        if watched is self.recent_list and event.type() == QEvent.Type.KeyPress \
                and event.key() == Qt.Key.Key_Delete and self.recent_list.currentItem() is not None:
            self.remove_requested.emit(self.recent_list.currentItem().data(PATH_ROLE))
            return True
        return super().eventFilter(watched, event)

    # ── opening ───────────────────────────────────────────────────────────

    def browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open recording", self.start_folder, FILE_FILTER)
        if path:
            self.open_requested.emit(str(Path(path)))  # Qt gives / on Windows too

    @staticmethod
    def _dropped_file(event) -> str | None:
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        files = [str(Path(url.toLocalFile())) for url in urls if url.isLocalFile()]
        return files[0] if files else None

    def dragEnterEvent(self, event) -> None:
        if self._dropped_file(event):
            event.acceptProposedAction()
            theme.set_role(self.drop_zone, "dropzone", state="active")

    def dragLeaveEvent(self, event) -> None:
        theme.set_role(self.drop_zone, "dropzone")

    def dropEvent(self, event) -> None:
        theme.set_role(self.drop_zone, "dropzone")
        path = self._dropped_file(event)
        if path:
            event.acceptProposedAction()
            self.open_requested.emit(path)
