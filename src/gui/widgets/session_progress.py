"""The panel shown while a session starts, stops, goes back or closes.

It dims the window and lists every device with its current step (connecting,
connected, starting…), a spinner, tick or cross, and the time it has taken so
far, so a slow or failing device is easy to spot. The steps come from the
orchestrator's progress (``DevicesController.on_device_step``). Starting can be
cancelled; the other flows can't.
"""
from __future__ import annotations

import time

from PyQt6.QtCore import QEvent, QRectF, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from src.ui_common import theme
from src.ui_common.icons import icon

# (step, status) -> what a device row says.
STEP_TEXT = {
    ("connect", "started"): "Connecting…",
    ("connect", "done"): "Connected",
    ("connect", "failed"): "Could not connect",
    ("calibrate", "started"): "Calibrating…",
    ("calibrate", "done"): "Calibrated",
    ("calibrate", "failed"): "Calibration failed",
    ("start", "started"): "Starting…",
    ("start", "done"): "Started",
    ("start", "failed"): "Could not start",
    ("stop", "started"): "Stopping…",
    ("stop", "done"): "Stopped",
    ("stop", "failed"): "Could not stop",
    ("disconnect", "started"): "Disconnecting…",
    ("disconnect", "done"): "Disconnected",
    ("disconnect", "failed"): "Could not disconnect",
}
WAITING = "Waiting"

# Session state -> the line under the panel's title.
STATE_TEXT = {
    "idle": "Preparing…",
    "connecting": "Connecting to the devices…",
    "connected": "Connected",
    "calibrating": "Calibrating…",
    "starting": "Starting the recording…",
    "recording": "Recording started",
    "paused": "Paused",
    "stopping": "Stopping the recording…",
    "disconnecting": "Disconnecting the devices…",
    "error": "Something went wrong",
}


def format_duration(seconds: float) -> str:
    minutes, secs = divmod(max(0, int(seconds)), 60)
    return f"{minutes}:{secs:02d}"


class Spinner(QWidget):
    """A small turning arc in the accent colour."""

    def __init__(self, size: int = 16, parent=None):
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._angle = 0
        self._timer = QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._turn)

    def _turn(self) -> None:
        self._angle = (self._angle + 30) % 360
        self.update()

    def showEvent(self, event) -> None:
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(2, 2, self.width() - 4, self.height() - 4)
        painter.setPen(QPen(QColor(theme.TOKENS.border_strong), 2))
        painter.drawEllipse(rect)
        pen = QPen(QColor(theme.TOKENS.accent), 2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        painter.drawArc(rect, -self._angle * 16, 100 * 16)


class DeviceProgressRow:
    """One device: status mark, name, step text and time (widgets in the panel's grid)."""

    def __init__(self, name: str, started_at: float):
        self.name = name
        self.started_at = started_at
        self.finished_at: float | None = started_at  # nothing running yet
        self.step: str | None = None
        self.status = "waiting"
        self.marks = QWidget()  # the spinner or the mark, in one cell
        marks_layout = QHBoxLayout(self.marks)
        marks_layout.setContentsMargins(0, 0, 0, 0)
        self.spinner = Spinner()
        self.mark = QLabel()
        self.mark.setFixedSize(16, 16)
        marks_layout.addWidget(self.spinner)
        marks_layout.addWidget(self.mark)
        self.name_label = QLabel(name)
        self.name_label.setProperty("role", "toast-title")
        self.step_label = theme.label(WAITING, "muted")
        self.time_label = theme.tabular(theme.label("", "muted"))
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._show_mark()

    @property
    def text(self) -> str:
        return self.step_label.text()

    def widgets(self) -> list[QWidget]:
        return [self.marks, self.name_label, self.step_label, self.time_label]

    def set_step(self, step: str, status: str, now: float) -> None:
        self.step, self.status = step, status
        self.step_label.setText(STEP_TEXT.get((step, status), f"{step} {status}"))
        theme.set_role(self.step_label, "muted" if status != "failed" else "", state="error" if status == "failed" else None)
        self.finished_at = None if status == "started" else now
        self._show_mark()
        self.tick(now)

    def tick(self, now: float) -> None:
        if self.step is None:
            return
        end = self.finished_at if self.finished_at is not None else now
        self.time_label.setText(format_duration(end - self.started_at))

    def _show_mark(self) -> None:
        running = self.status == "started"
        self.spinner.setVisible(running)
        self.mark.setVisible(not running)
        if self.status == "done":
            self.mark.setPixmap(icon("check", theme.TOKENS.ok).pixmap(QSize(16, 16)))
        elif self.status == "failed":
            self.mark.setPixmap(icon("circle-x", theme.TOKENS.err).pixmap(QSize(16, 16)))
        else:  # waiting
            self.mark.setPixmap(icon("clock", theme.TOKENS.muted).pixmap(QSize(16, 16)))


class SessionProgressPanel(QWidget):
    """A dimmed overlay over its parent with a card in the middle (``open`` / ``close_panel``).

    ``blocks``: the widgets under it that take no clicks or keys while it is shown.
    """

    cancel_requested = pyqtSignal()
    CARD_WIDTH = 480

    def __init__(self, parent: QWidget, blocks: list[QWidget] = ()):
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.rows: dict[str, DeviceProgressRow] = {}
        self._cancellable = False
        self._blocks = list(blocks)
        self._disabled: list[QWidget] = []

        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.card = QFrame()
        self.card.setProperty("role", "panel")
        self.card.setFixedWidth(self.CARD_WIDTH)
        outer.addWidget(self.card, alignment=Qt.AlignmentFlag.AlignCenter)

        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(20, 18, 20, 16)
        card_layout.setSpacing(12)
        self.title_label = theme.label("", "dialog-title")
        self.state_label = theme.label("", "muted")
        card_layout.addWidget(self.title_label)
        card_layout.addWidget(self.state_label)

        self._grid_box = QWidget()
        self._grid = QGridLayout(self._grid_box)
        self._grid.setContentsMargins(0, 4, 0, 4)
        self._grid.setHorizontalSpacing(10)
        self._grid.setVerticalSpacing(10)
        self._grid.setColumnStretch(2, 1)
        card_layout.addWidget(self._grid_box)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self._cancel)
        buttons.addWidget(self.cancel_button)
        card_layout.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        parent.installEventFilter(self)
        self.hide()

    # -- opening and closing ---------------------------------------------
    def open(self, title: str, device_names: list[str], *, cancellable: bool) -> None:
        """Show the panel for a new flow, every device waiting."""
        for row in self.rows.values():
            for widget in row.widgets():
                self._grid.removeWidget(widget)
                widget.hide()
                widget.deleteLater()
        self.rows.clear()
        now = time.monotonic()
        for index, name in enumerate(device_names):
            row = DeviceProgressRow(name, now)
            self.rows[name] = row
            for column, widget in enumerate(row.widgets()):
                self._grid.addWidget(widget, index, column)
        self._grid_box.setVisible(bool(device_names))
        self.title_label.setText(title)
        self.state_label.setText("")
        self._cancellable = cancellable
        self.cancel_button.setVisible(cancellable)
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("Cancel")
        self._cover_parent()
        self._block_siblings(True)
        self.show()
        self.raise_()
        self.setFocus()
        self._timer.start()

    def close_panel(self) -> None:
        self._timer.stop()
        self._block_siblings(False)
        self.hide()

    # -- progress -----------------------------------------------------------
    def set_state(self, state: str) -> None:
        self.state_label.setText(STATE_TEXT.get(state, state.capitalize()))

    def set_detail(self, text: str) -> None:
        """What the flow is doing besides the devices (e.g. building the HDF5 file), under the title."""
        self.state_label.setText(text)

    def device_step(self, name: str, step: str, status: str) -> None:
        row = self.rows.get(name)
        if row is not None:
            row.set_step(step, status, time.monotonic())

    def _tick(self) -> None:
        now = time.monotonic()
        for row in self.rows.values():
            row.tick(now)

    # -- cancelling ---------------------------------------------------------
    def _cancel(self) -> None:
        if not self._cancellable or not self.cancel_button.isEnabled():
            return
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText("Cancelling…")
        self.cancel_requested.emit()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._cancel()
            return
        super().keyPressEvent(event)

    # -- covering the window ------------------------------------------------
    def _cover_parent(self) -> None:
        self.setGeometry(self.parentWidget().rect())

    def _block_siblings(self, block: bool) -> None:
        """While shown, the screens underneath take no clicks or keys."""
        if block:
            if self._disabled:
                return  # already blocked (opened again for the next flow)
            self._disabled = [widget for widget in self._blocks if widget.isEnabled()]
            for child in self._disabled:
                child.setEnabled(False)
        else:
            for child in self._disabled:
                child.setEnabled(True)
            self._disabled = []

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Resize and self.isVisible():
            self._cover_parent()
        return super().eventFilter(watched, event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(5, 7, 10, 150))
