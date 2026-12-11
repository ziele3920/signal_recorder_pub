"""One style for every question and message box.

An icon, a short title, what happened, optionally the technical details behind
a button, and buttons named after what they do (Delete, Keep editing…), with a
destructive action in red.

- ``inform(parent, title, text, kind=…, details=…)``: a message with OK.
- ``confirm(parent, title, text, action=…, danger=…) -> bool``.
- ``choose(parent, title, text, choices, default=…, escape=…) -> key``.
- ``MessageDialog`` itself, e.g. non-modal and updated in place (the error window).
"""
from __future__ import annotations

from dataclasses import dataclass

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.ui_common import theme
from src.ui_common.icons import icon

KINDS = {  # kind -> (icon, token, theme state of the icon's circle)
    "info": ("info", "accent", ""),
    "question": ("circle-alert", "accent", ""),
    "warning": ("triangle-alert", "warn", "warn"),
    "error": ("circle-x", "err", "error"),
    "danger": ("trash-2", "err", "error"),
}


@dataclass(frozen=True)
class Choice:
    key: str
    label: str
    role: str | None = None  # "primary", "danger" or None


class MessageDialog(QDialog):
    def __init__(self, parent: QWidget | None, title: str, text: str, *, kind: str = "info",
                 choices: list[Choice] | None = None, default: str | None = None,
                 escape: str | None = None, details: str | None = None):
        super().__init__(parent)
        choices = choices or [Choice("ok", "OK", "primary")]
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(440)
        self.setMaximumWidth(620)
        self.escape_key = escape or choices[0].key
        self.choice = self.escape_key

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(14)
        body = QHBoxLayout()
        body.setSpacing(14)
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(40, 40)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_label.setProperty("role", "dialog-icon")
        body.addWidget(self.icon_label, alignment=Qt.AlignmentFlag.AlignTop)

        texts = QVBoxLayout()
        texts.setSpacing(6)
        self.title_label = theme.label(title, "dialog-title")
        self.title_label.setWordWrap(True)
        self.text_label = QLabel(text)
        self.text_label.setWordWrap(True)
        self.text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        texts.addWidget(self.title_label)
        texts.addWidget(self.text_label)
        body.addLayout(texts, stretch=1)
        root.addLayout(body)

        self.details_edit = QPlainTextEdit(details or "")
        self.details_edit.setReadOnly(True)
        self.details_edit.setProperty("role", "details")
        self.details_edit.setFont(theme.mono_font(9))
        self.details_edit.setFixedHeight(110)
        self.details_edit.hide()
        root.addWidget(self.details_edit)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.details_button = QPushButton("Show details")
        self.details_button.setProperty("role", "ghost")
        self.details_button.clicked.connect(self._toggle_details)
        self.details_button.setVisible(bool(details))
        buttons.addWidget(self.details_button)
        buttons.addStretch(1)
        self.buttons: dict[str, QPushButton] = {}
        for choice in choices:
            button = QPushButton(choice.label)
            if choice.role:
                button.setProperty("role", choice.role)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, key=choice.key: self._choose(key))
            buttons.addWidget(button)
            self.buttons[choice.key] = button
        default_button = self.buttons.get(default or choices[-1].key)
        if default_button is not None:
            default_button.setDefault(True)
            default_button.setFocus()
        root.addLayout(buttons)
        self.set_kind(kind)

    # -- content ------------------------------------------------------------
    def title(self) -> str:
        return self.title_label.text()

    def text(self) -> str:
        return self.text_label.text()

    def details(self) -> str:
        return self.details_edit.toPlainText()

    def set_message(self, title: str, text: str, kind: str | None = None) -> None:
        self.setWindowTitle(title)
        self.title_label.setText(title)
        self.text_label.setText(text)
        if kind:
            self.set_kind(kind)

    def set_kind(self, kind: str) -> None:
        icon_name, token, state = KINDS[kind]
        self.kind = kind
        self.icon_label.setPixmap(icon(icon_name, getattr(theme.TOKENS, token)).pixmap(QSize(22, 22)))
        theme.set_role(self.icon_label, state=state)

    def button(self, key: str) -> QPushButton:
        return self.buttons[key]

    # -- answers ------------------------------------------------------------
    def _choose(self, key: str) -> None:
        self.choice = key
        self.accept()

    def reject(self) -> None:  # Esc or the window's X
        self.choice = self.escape_key
        super().reject()

    def _toggle_details(self) -> None:
        shown = not self.details_edit.isVisible()
        self.details_edit.setVisible(shown)
        self.details_button.setText("Hide details" if shown else "Show details")
        self.adjustSize()


def inform(parent: QWidget | None, title: str, text: str, *, kind: str = "warning",
           details: str | None = None) -> None:
    """A message with OK (modal)."""
    MessageDialog(parent, title, text, kind=kind, details=details).exec()


def confirm(parent: QWidget | None, title: str, text: str, *, action: str, danger: bool = False,
            cancel: str = "Cancel") -> bool:
    """Ask before doing ``action``; True when the user chose it. A dangerous action is red and
    not the default."""
    dialog = MessageDialog(
        parent, title, text, kind="danger" if danger else "question",
        choices=[Choice("cancel", cancel), Choice("ok", action, "danger" if danger else "primary")],
        default="cancel" if danger else "ok", escape="cancel",
    )
    dialog.exec()
    return dialog.choice == "ok"


def choose(parent: QWidget | None, title: str, text: str, choices: list[Choice], *,
           default: str | None = None, escape: str | None = None, kind: str = "question") -> str:
    """Ask a question with several answers; returns the chosen key (``escape`` on Esc)."""
    dialog = MessageDialog(parent, title, text, kind=kind, choices=choices, default=default, escape=escape)
    dialog.exec()
    return dialog.choice
