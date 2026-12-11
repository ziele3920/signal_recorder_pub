"""The session's events as a list: time from the start and what happened; a click shows that moment.

Only the groups shown on the plots are listed (markers, notes, the recorder's
own). ``event_activated(time)`` asks the session window to centre its window
there.
"""
from __future__ import annotations

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtWidgets import QAbstractItemView, QHBoxLayout, QListWidget, QListWidgetItem, QVBoxLayout, QWidget

from src.recording_io import MARKER, NOTE, Event
from src.ui_common import theme
from src.ui_common.icons import icon
from src.viewer.time_axis import format_elapsed

TIME_ROLE = Qt.ItemDataRole.UserRole
ICONS = {MARKER: ("flag", "accent"), NOTE: ("message-square", "accent")}
SYSTEM_ICON = ("info", "muted")


class EventList(QWidget):
    event_activated = pyqtSignal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        head = QHBoxLayout()
        head.addWidget(theme.section_label("Events"))
        head.addStretch(1)
        self.count_label = theme.label("", "caption")
        head.addWidget(self.count_label)
        layout.addLayout(head)
        self.list = QListWidget()
        self.list.setObjectName("eventList")
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setIconSize(QSize(14, 14))
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)  # the whole text in the tooltip
        self.list.itemClicked.connect(self._activate)
        self.list.itemActivated.connect(self._activate)
        layout.addWidget(self.list, stretch=1)
        self.empty_label = theme.label("No events to show.", "muted")
        layout.addWidget(self.empty_label)

    def set_events(self, events: list[Event], start: float, groups: set[str]) -> None:
        self.list.clear()
        shown = [event for event in events if event.category in groups]
        for event in shown:
            name, token = ICONS.get(event.category, SYSTEM_ICON)
            item = QListWidgetItem(icon(name, getattr(theme.TOKENS, token)),
                                   f"{format_elapsed(event.time - start, 0.1)}   {event.describe()}")
            item.setData(TIME_ROLE, event.time)
            item.setToolTip(event.describe())
            self.list.addItem(item)
        total = len(events)
        self.count_label.setText(f"{len(shown)} of {total}" if len(shown) != total else str(total))
        self.list.setVisible(bool(shown))
        self.empty_label.setVisible(not shown)

    def texts(self) -> list[str]:
        return [self.list.item(i).text() for i in range(self.list.count())]

    def _activate(self, item: QListWidgetItem) -> None:
        self.event_activated.emit(float(item.data(TIME_ROLE)))
