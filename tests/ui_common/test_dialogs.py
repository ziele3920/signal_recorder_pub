"""One style for questions and messages (dialogs.py)."""

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from src.ui_common.widgets import dialogs
from tests.gui.qt_helpers import run_modal


def test_inform_shows_the_message_with_ok(qtbot):
    seen = []

    def check_and_close(dialog):
        seen.append((dialog.windowTitle(), dialog.title(), dialog.text(), dialog.kind, list(dialog.buttons)))
        dialog.button("ok").click()

    run_modal(lambda: dialogs.inform(None, "Configuration not saved", "The file can't be read.", kind="error"),
              [check_and_close])
    assert seen == [("Configuration not saved", "Configuration not saved", "The file can't be read.", "error", ["ok"])]


def test_confirm_names_the_action_and_a_dangerous_one_is_not_the_default(qtbot):
    answers = []

    def check(dialog):
        delete, cancel = dialog.button("ok"), dialog.button("cancel")
        assert delete.text() == "Delete" and delete.property("role") == "danger"
        assert cancel.isDefault() and not delete.isDefault()
        answers.append(dialog.kind)
        delete.click()

    result = []
    run_modal(lambda: result.append(dialogs.confirm(None, "Delete configuration", "Delete 'Lab'?",
                                                    action="Delete", danger=True)), [check])
    assert result == [True] and answers == ["danger"]

    run_modal(lambda: result.append(dialogs.confirm(None, "Stop", "Stop?", action="Stop")),
              [lambda dialog: dialog.button("cancel").click()])
    assert result == [True, False]


def test_escape_gives_the_escape_answer(qtbot):
    result = []
    choices = [dialogs.Choice("discard", "Discard changes", "danger"), dialogs.Choice("keep", "Keep editing"),
               dialogs.Choice("save", "Save", "primary")]
    run_modal(lambda: result.append(dialogs.choose(None, "Unsaved changes", "Save?", choices,
                                                   default="save", escape="keep")),
              [lambda dialog: QTest.keyClick(dialog, Qt.Key.Key_Escape)])
    assert result == ["keep"]

    def save_is_the_default(dialog):
        assert dialog.button("save").isDefault()
        dialog.button("save").click()

    run_modal(lambda: result.append(dialogs.choose(None, "Unsaved changes", "Save?", choices, default="save")),
              [save_is_the_default])
    assert result == ["keep", "save"]


def test_details_are_behind_a_button(qtbot):
    dialog = dialogs.MessageDialog(None, "Unable to start recording", "Could not connect.", details="Fake: refused")
    qtbot.addWidget(dialog)
    dialog.show()
    assert dialog.details() == "Fake: refused" and dialog.details_edit.isHidden()
    dialog.details_button.click()
    assert dialog.details_edit.isVisible() and dialog.details_button.text() == "Hide details"

    plain = dialogs.MessageDialog(None, "Note", "No details.")
    qtbot.addWidget(plain)
    assert not plain.details_button.isVisibleTo(plain)


def test_a_dialog_can_be_updated_in_place(qtbot):
    dialog = dialogs.MessageDialog(None, "Error", "One", kind="warning")
    qtbot.addWidget(dialog)
    dialog.set_message("Errors", "1. One\n2. Two", "error")
    assert (dialog.windowTitle(), dialog.title(), dialog.text(), dialog.kind) == ("Errors", "Errors", "1. One\n2. Two", "error")
    assert dialog.icon_label.property("state") == "error"


def test_the_gui_has_one_dialog_style():
    """Questions and messages go through dialogs.py, not QMessageBox."""
    from pathlib import Path

    offenders = [str(p) for p in Path("src/gui").rglob("*.py") if "QMessageBox" in p.read_text(encoding="utf-8")]
    assert offenders == []
