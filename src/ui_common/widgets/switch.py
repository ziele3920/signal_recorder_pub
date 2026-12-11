"""An on/off switch: a checkable button drawn as a pill with a knob (Space toggles it)."""
from __future__ import annotations

from PyQt6.QtCore import QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import QAbstractButton, QSizePolicy

from src.ui_common import theme


class Switch(QAbstractButton):
    WIDTH, HEIGHT = 34, 18

    def __init__(self, checked: bool = False, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        return QSize(self.WIDTH + 4, self.HEIGHT + 4)  # + room for the focus ring

    def paintEvent(self, event) -> None:
        tokens = theme.TOKENS
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = QRectF(2, 2, self.WIDTH, self.HEIGHT)
        on = self.isChecked()
        color = QColor(tokens.accent if on else tokens.border_strong)
        if not self.isEnabled():
            color.setAlpha(110)
        elif self.underMouse():
            color = color.lighter(115)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(track, self.HEIGHT / 2, self.HEIGHT / 2)
        knob = self.HEIGHT - 6
        x = track.right() - knob - 3 if on else track.left() + 3
        painter.setBrush(QColor(tokens.on_accent if on else tokens.text))
        painter.drawEllipse(QRectF(x, track.top() + 3, knob, knob))
        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(tokens.accent_hover), 1.5))
            painter.drawRoundedRect(track.adjusted(-1.5, -1.5, 1.5, 1.5), self.HEIGHT / 2 + 1.5, self.HEIGHT / 2 + 1.5)

    def enterEvent(self, event) -> None:
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.update()
        super().leaveEvent(event)
