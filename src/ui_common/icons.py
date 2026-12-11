"""Icons: Lucide outline icons (``assets/icons``, ISC licence) tinted to the theme.

``icon(name)`` gives a ``QIcon`` drawn in the theme's text colour (muted when
the widget is disabled); pass ``color`` for another one, e.g. ``on_accent`` on
a primary button. Icons are drawn from the SVG at every size Qt asks for, so
they stay sharp at any display scaling.
"""
from __future__ import annotations

from functools import lru_cache

from PyQt6.QtCore import QByteArray, QRectF, QSize, Qt
from PyQt6.QtGui import QIcon, QIconEngine, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QAbstractButton

from src.ui_common import theme

DEFAULT_SIZE = 16


def icon_names() -> list[str]:
    return sorted(path.stem for path in theme.ICONS_DIR.glob("*.svg"))


def has_icon(name: str) -> bool:
    return bool(name) and (theme.ICONS_DIR / f"{name}.svg").is_file()


def device_icon(name: str) -> str:
    """A plugin's icon (``BaseDevice.ICON``), or a generic one if it is not shipped."""
    return name if has_icon(name) else "activity"


class _SvgIconEngine(QIconEngine):
    def __init__(self, name: str, color: str, disabled_color: str):
        super().__init__()
        self._name = name
        self._color = color
        self._disabled_color = disabled_color
        self._renderers: dict[str, QSvgRenderer] = {}

    def _renderer(self, mode: QIcon.Mode) -> QSvgRenderer:
        color = self._disabled_color if mode == QIcon.Mode.Disabled else self._color
        renderer = self._renderers.get(color)
        if renderer is None:
            renderer = QSvgRenderer(QByteArray(theme.tinted_svg(self._name, color)))
            self._renderers[color] = renderer
        return renderer

    def paint(self, painter: QPainter, rect, mode, state) -> None:
        self._renderer(mode).render(painter, QRectF(rect))

    def pixmap(self, size: QSize, mode, state) -> QPixmap:
        pixmap = QPixmap(size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        self._renderer(mode).render(painter, QRectF(0, 0, size.width(), size.height()))
        painter.end()
        return pixmap

    def scaledPixmap(self, size: QSize, mode, state, scale: float) -> QPixmap:
        pixmap = self.pixmap(QSize(round(size.width() * scale), round(size.height() * scale)), mode, state)
        pixmap.setDevicePixelRatio(scale)
        return pixmap

    def clone(self) -> QIconEngine:
        return _SvgIconEngine(self._name, self._color, self._disabled_color)


@lru_cache(maxsize=None)
def icon(name: str, color: str | None = None) -> QIcon:
    """Icon ``name`` (a file in ``assets/icons``) in ``color`` (default: the theme's text)."""
    if not (theme.ICONS_DIR / f"{name}.svg").is_file():
        raise ValueError(f"No icon named {name!r}")
    return QIcon(_SvgIconEngine(name, color or theme.TOKENS.text, theme.TOKENS.disabled))


def set_icon(button: QAbstractButton, name: str, color: str | None = None, size: int = DEFAULT_SIZE) -> QAbstractButton:
    """Put icon ``name`` on ``button``; primary and danger buttons get matching colours."""
    if color is None:
        role = button.property("role")
        if role == "primary":
            color = theme.TOKENS.on_accent
        elif role == "danger":
            color = theme.TOKENS.err
        elif role == "ghost":
            color = theme.TOKENS.muted
    button.setIcon(icon(name, color))
    button.setIconSize(QSize(size, size))
    return button
