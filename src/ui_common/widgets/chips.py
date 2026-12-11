"""Small labels used across screens: chips (a stream, a marker) and a device type's icon tile."""
from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import QLabel

from src.ui_common import theme
from src.ui_common.icons import icon


def chip(text: str, state: str | None = None) -> QLabel:
    """A rounded label; state ``off`` draws it as an outline (e.g. *not used*)."""
    label = theme.label(text, "chip")
    if state:
        label.setProperty("state", state)
    return label


def icon_tile(name: str, size: int = 32, icon_size: int = 18) -> QLabel:
    """A device type's icon on a tinted square."""
    tile = theme.label("", "icon-tile")
    tile.setFixedSize(size, size)
    tile.setAlignment(Qt.AlignmentFlag.AlignCenter)
    tile.setPixmap(icon(name, theme.TOKENS.accent).pixmap(QSize(icon_size, icon_size)))
    return tile
