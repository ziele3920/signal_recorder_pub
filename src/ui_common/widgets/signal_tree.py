"""The signals to plot, as a tree device › stream › signal with tick boxes.

A heading with All / None (they act on the signals the filter shows), a filter
field, and the tree: ticking a device or stream ticks its signals, each device
and stream shows how many of its signals are ticked. Signals are keyed
``device:stream:signal``.
"""
from __future__ import annotations

from collections import OrderedDict
from typing import Iterable

from PyQt6.QtCore import QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.ui_common import theme
from src.ui_common.icons import icon

KEY_ROLE = Qt.ItemDataRole.UserRole
# A stream with more signals than this starts collapsed.
EXPANDED_UP_TO = 16


class SignalTree(QWidget):
    """Choose the signals to show; ``selection_changed`` sends the ticked keys (once per change,
    however many tick boxes it touched)."""

    selection_changed = pyqtSignal(list)
    # Right click on a row: the streams (``device:stream``) it stands for, its signal key (a signal's
    # row; "" for a device or stream) and the global position.
    menu_requested = pyqtSignal(list, str, QPoint)

    def __init__(self, parent=None, title: str = "Signals"):
        super().__init__(parent)
        self._items: list[QTreeWidgetItem] = []
        self._push_timer = QTimer(self)
        self._push_timer.setSingleShot(True)
        self._push_timer.setInterval(0)
        self._push_timer.timeout.connect(self._push_selection)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        head = QHBoxLayout()
        head.addWidget(theme.section_label(title))
        head.addStretch(1)
        self.select_all_button = QPushButton("All")
        self.select_all_button.setProperty("role", "ghost")
        self.select_all_button.setToolTip("Show every signal listed (after the filter)")
        self.select_all_button.clicked.connect(lambda: self._set_all(Qt.CheckState.Checked))
        self.clear_all_button = QPushButton("None")
        self.clear_all_button.setProperty("role", "ghost")
        self.clear_all_button.setToolTip("Hide every signal listed (after the filter)")
        self.clear_all_button.clicked.connect(lambda: self._set_all(Qt.CheckState.Unchecked))
        head.addWidget(self.select_all_button)
        head.addWidget(self.clear_all_button)
        layout.addLayout(head)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter signals")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.addAction(icon("search", theme.TOKENS.muted), QLineEdit.ActionPosition.LeadingPosition)
        self.filter_edit.textChanged.connect(self._apply_filter)
        layout.addWidget(self.filter_edit)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(14)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_menu)
        layout.addWidget(self.tree, stretch=1)

    # ── Public API ────────────────────────────────────────────────────────────

    def set_signal_keys(self, signal_keys: Iterable[str], checked: Iterable[str] | None = None) -> None:
        """List these signals (in this order), ticked if in ``checked`` (default: all). No signal sent."""
        signal_keys = list(signal_keys)
        ticked = set(signal_keys if checked is None else checked)
        groups: OrderedDict[str, OrderedDict[str, list[tuple[str, str]]]] = OrderedDict()
        for key in signal_keys:
            device, stream, signal = (key.split(":", 2) + ["", ""])[:3]
            groups.setdefault(device, OrderedDict()).setdefault(stream, []).append((signal, key))

        self.tree.blockSignals(True)
        self.tree.clear()
        self._items = []
        checkable = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
        for device, streams in groups.items():
            device_item = QTreeWidgetItem(self.tree, [device, ""])
            device_item.setFlags(checkable | Qt.ItemFlag.ItemIsAutoTristate)
            font = device_item.font(0)
            font.setBold(True)
            device_item.setFont(0, font)
            for stream, signals in streams.items():
                stream_item = QTreeWidgetItem(device_item, [stream, ""])
                stream_item.setFlags(checkable | Qt.ItemFlag.ItemIsAutoTristate)
                for signal, key in signals:
                    item = QTreeWidgetItem(stream_item, [signal, ""])
                    item.setFlags(checkable | Qt.ItemFlag.ItemNeverHasChildren)
                    item.setCheckState(0, Qt.CheckState.Checked if key in ticked else Qt.CheckState.Unchecked)
                    item.setData(0, KEY_ROLE, key)
                    item.setToolTip(0, key)
                    self._items.append(item)
                stream_item.setExpanded(len(signals) <= EXPANDED_UP_TO)
            device_item.setExpanded(True)
        self.tree.blockSignals(False)
        self._update_counts()
        self._apply_filter(self.filter_edit.text())

    def signal_count(self) -> int:
        return len(self._items)

    def checked_keys(self) -> list[str]:
        """The ticked signals, in the tree's order."""
        return [item.data(0, KEY_ROLE) for item in self._items if item.checkState(0) == Qt.CheckState.Checked]

    @staticmethod
    def stream_ids_at(item: QTreeWidgetItem) -> list[str]:
        """The streams (``device:stream``) of a tree item: its own, or a device's all."""
        while item.childCount() == 0 and item.parent() is not None:
            item = item.parent()  # a signal: its stream
        if item.parent() is None:  # a device
            return [f"{item.text(0)}:{item.child(i).text(0)}" for i in range(item.childCount())]
        return [f"{item.parent().text(0)}:{item.text(0)}"]

    # ── Internals ─────────────────────────────────────────────────────────────

    def _on_item_changed(self, _item: QTreeWidgetItem, _column: int = 0) -> None:
        # Ticking a device or stream ticks its signals (one change each): send once.
        self._push_timer.start()

    def _push_selection(self) -> None:
        self._push_timer.stop()
        self._update_counts()
        self.selection_changed.emit(self.checked_keys())

    def _on_menu(self, position) -> None:
        item = self.tree.itemAt(position)
        if item is not None:
            self.menu_requested.emit(self.stream_ids_at(item), item.data(0, KEY_ROLE) or "",
                                     self.tree.viewport().mapToGlobal(position))

    def _set_all(self, state: Qt.CheckState) -> None:
        # All / None act only on the signals shown by the filter.
        for item in self._items:
            if not item.isHidden():
                item.setCheckState(0, state)
        self._push_selection()

    def _update_counts(self) -> None:
        self.tree.blockSignals(True)
        for index in range(self.tree.topLevelItemCount()):
            device_item = self.tree.topLevelItem(index)
            device_total = device_shown = 0
            for stream_index in range(device_item.childCount()):
                stream_item = device_item.child(stream_index)
                signals = [stream_item.child(i) for i in range(stream_item.childCount())]
                shown = sum(1 for item in signals if item.checkState(0) == Qt.CheckState.Checked)
                stream_item.setText(1, f"{shown} of {len(signals)}")
                device_total += len(signals)
                device_shown += shown
            device_item.setText(1, f"{device_shown} of {device_total}")
        self.tree.blockSignals(False)

    def _apply_filter(self, text: str) -> None:
        """Show the signals whose name (or stream or device) contains ``text``."""
        needle = text.strip().lower()
        for index in range(self.tree.topLevelItemCount()):
            device_item = self.tree.topLevelItem(index)
            device_visible = False
            for stream_index in range(device_item.childCount()):
                stream_item = device_item.child(stream_index)
                context = f"{device_item.text(0)} {stream_item.text(0)}".lower()
                stream_visible = False
                for i in range(stream_item.childCount()):
                    item = stream_item.child(i)
                    match = not needle or needle in item.text(0).lower() or needle in context
                    item.setHidden(not match)
                    stream_visible = stream_visible or match
                stream_item.setHidden(not stream_visible)
                if needle and stream_visible:
                    stream_item.setExpanded(True)
                device_visible = device_visible or stream_visible
            device_item.setHidden(not device_visible)
