"""Toasts: short messages in the bottom-right corner that don't interrupt.

``ToastHost.show_toast(text, kind=…, title=…, sticky=…)``. A toast fades after
``timeout_ms`` (the timer waits while the mouse is over it); a sticky one stays
until its close button is clicked — for messages the user must not miss, such as
a plugin's notice. Questions and errors are dialogs, not toasts.
"""
from __future__ import annotations

from PyQt6.QtCore import QEvent, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QFrame, QGraphicsDropShadowEffect, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from src.ui_common import theme
from src.ui_common.icons import icon, set_icon

KINDS = {  # kind -> (icon, token)
    "info": ("info", "accent"),
    "success": ("circle-check", "ok"),
    "warning": ("triangle-alert", "warn"),
    "error": ("circle-x", "err"),
}
WIDTH = 420
DEFAULT_TIMEOUT_MS = 4500
MAX_TOASTS = 4


class Toast(QFrame):
    closed = pyqtSignal(object)

    def __init__(self, text: str, *, kind: str = "info", title: str | None = None, sticky: bool = False,
                 timeout_ms: int = DEFAULT_TIMEOUT_MS, parent=None):
        super().__init__(parent)
        if kind not in KINDS:
            raise ValueError(f"Unknown toast kind {kind!r}")
        self.kind, self.sticky = kind, sticky
        self.setProperty("role", "toast")
        self.setFixedWidth(WIDTH)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 110))
        self.setGraphicsEffect(shadow)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 8, 10)
        layout.setSpacing(10)
        icon_name, token = KINDS[kind]
        badge = QLabel()
        badge.setPixmap(icon(icon_name, getattr(theme.TOKENS, token)).pixmap(QSize(18, 18)))
        badge.setFixedSize(18, 18)
        layout.addWidget(badge, alignment=Qt.AlignmentFlag.AlignTop)

        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title_label = theme.label(title or "", "toast-title")
        self.title_label.setVisible(bool(title))
        self.text_label = QLabel(text)
        self.text_label.setWordWrap(True)
        # Selectable, e.g. to copy an address from a plugin's notice.
        self.text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        texts.addWidget(self.title_label)
        texts.addWidget(self.text_label)
        layout.addLayout(texts, stretch=1)

        self.close_button = QPushButton()
        self.close_button.setProperty("role", "ghost")
        set_icon(self.close_button, "x", size=14)
        self.close_button.setToolTip("Close")
        self.close_button.setFixedSize(26, 26)
        self.close_button.clicked.connect(self.dismiss)
        layout.addWidget(self.close_button, alignment=Qt.AlignmentFlag.AlignTop)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(int(timeout_ms))
        self._timer.timeout.connect(self.dismiss)
        if not sticky:
            self._timer.start()

    def text(self) -> str:
        return self.text_label.text()

    def title(self) -> str:
        return self.title_label.text()

    def dismiss(self) -> None:
        self._timer.stop()
        self.hide()
        self.closed.emit(self)
        self.deleteLater()

    def enterEvent(self, event) -> None:  # keep it while it is being read
        self._timer.stop()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if not self.sticky:
            self._timer.start()
        super().leaveEvent(event)


class ToastHost(QWidget):
    """Stacks toasts in the bottom-right corner of its parent; the newest is at the bottom."""

    MARGIN = 16

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(12, 12, 12, 12)  # room for the shadow
        self._layout.setSpacing(8)
        self._toasts: list[Toast] = []
        parent.installEventFilter(self)
        self.hide()

    def show_toast(self, text: str, *, kind: str = "info", title: str | None = None, sticky: bool = False,
                   timeout_ms: int = DEFAULT_TIMEOUT_MS) -> Toast:
        toast = Toast(text, kind=kind, title=title, sticky=sticky, timeout_ms=timeout_ms, parent=self)
        toast.closed.connect(self._forget)
        self._toasts.append(toast)
        self._layout.addWidget(toast)
        # Too many: the oldest non-sticky ones go first.
        while len(self._toasts) > MAX_TOASTS:
            oldest = next((t for t in self._toasts if not t.sticky), self._toasts[0])
            oldest.dismiss()
        self._place()
        QTimer.singleShot(0, self._place)  # again once the window has laid it out and styled it
        return toast

    def toasts(self) -> list[Toast]:
        return list(self._toasts)

    def _forget(self, toast: Toast) -> None:
        if toast in self._toasts:
            self._toasts.remove(toast)
            self._layout.removeWidget(toast)
        self._place()

    def _place(self) -> None:
        if not self._toasts:
            self.hide()
            return
        for toast in self._toasts:
            # Word-wrapped text: the height follows from the fixed width.
            toast.ensurePolished()
            toast.setFixedHeight(toast.layout().totalHeightForWidth(WIDTH))
        self.show()
        self.adjustSize()
        parent = self.parentWidget()
        size = self.sizeHint()
        self.setGeometry(
            parent.width() - size.width() - self.MARGIN + 12,
            parent.height() - size.height() - self.MARGIN + 12,
            size.width(), size.height(),
        )
        self.raise_()

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Resize and self._toasts:
            self._place()
        return super().eventFilter(watched, event)
