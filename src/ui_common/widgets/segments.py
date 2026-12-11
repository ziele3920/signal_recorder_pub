"""Exclusive buttons side by side (a segmented control), e.g. the plots' columns or view."""
from __future__ import annotations

from typing import Iterable, Sequence

from PyQt6.QtWidgets import QButtonGroup, QHBoxLayout, QPushButton, QWidget


def segments(parent: QWidget, values: Iterable[int], tooltip: str = "", labels: Sequence[str] | None = None,
             width: int = 34, tooltips: Sequence[str] | None = None) -> tuple[QButtonGroup, QHBoxLayout]:
    """One checkable button per value (the value is the button's id; ``tooltip`` may use ``{}`` for
    it); add the returned layout to a row and listen to the group's ``idClicked``."""
    group = QButtonGroup(parent)
    group.setExclusive(True)
    row = QHBoxLayout()
    row.setSpacing(0)
    values = list(values)
    for index, value in enumerate(values):
        button = QPushButton(labels[index] if labels else str(value))
        button.setCheckable(True)
        button.setProperty("role", "segment")
        button.setProperty("position", "first" if index == 0 else "last" if index == len(values) - 1 else "middle")
        button.setFixedWidth(width)
        button.setToolTip(tooltips[index] if tooltips else tooltip.format(value))
        group.addButton(button, value)
        row.addWidget(button)
    return group, row


def toggle(text: str, tooltip: str, checked: bool = True, width: int | None = None) -> QPushButton:
    """A single on/off button in the segments' look (e.g. "Time lines")."""
    button = QPushButton(text)
    button.setCheckable(True)
    button.setChecked(checked)
    button.setProperty("role", "segment")
    button.setProperty("position", "single")
    button.setToolTip(tooltip)
    if width:
        button.setFixedWidth(width)  # room for its bold text when on
    return button
