"""How the user left the window: size, position, maximised state and panel layout.

Each app keeps its own file per checkout in the gitignored ``config/`` folder
(``*.local.ini``: the recorder's ``ui_state.local.ini``, next to its presets).
Losing it only means the window opens at its default size.
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QByteArray, QSettings

# The checkout's config folder (repo root/config).
CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


class UiState:
    def __init__(self, file_path: Path):
        self.file_path = Path(file_path)
        self._settings = QSettings(str(self.file_path), QSettings.Format.IniFormat)

    def window_geometry(self) -> QByteArray | None:
        value = self._settings.value("window/geometry")
        return value if isinstance(value, QByteArray) and not value.isEmpty() else None

    def set_window_geometry(self, geometry: QByteArray) -> None:
        self._settings.setValue("window/geometry", geometry)
        self._settings.sync()

    def number(self, key: str, default: int = 0) -> int:
        """A remembered whole number, e.g. the plots' frame rate."""
        try:
            return int(self._settings.value(f"numbers/{key}", default))
        except (TypeError, ValueError):
            return default

    def set_number(self, key: str, value: int) -> None:
        self._settings.setValue(f"numbers/{key}", int(value))
        self._settings.sync()

    def text(self, key: str, default: str = "") -> str:
        """A remembered choice by name, e.g. the plots' view."""
        value = self._settings.value(f"texts/{key}", default)
        return value if isinstance(value, str) else default

    def set_text(self, key: str, value: str) -> None:
        self._settings.setValue(f"texts/{key}", str(value))
        self._settings.sync()

    def flag(self, key: str, default: bool = False) -> bool:
        """A remembered on/off choice, e.g. a collapsed panel."""
        value = self._settings.value(f"flags/{key}", default)
        return value in (True, "true", "1", 1) if not isinstance(value, bool) else value

    def set_flag(self, key: str, value: bool) -> None:
        self._settings.setValue(f"flags/{key}", bool(value))
        self._settings.sync()
