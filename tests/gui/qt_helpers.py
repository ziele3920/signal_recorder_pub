"""Driving modal Qt dialogs from tests."""

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QFormLayout, QPushButton


def run_modal(open_dialog, steps, settle_ms=300):
    """Call ``open_dialog()`` (which ``exec()``s a modal dialog) and run ``steps`` on it.

    Each step gets the dialog and runs once the previous one returned. After the
    last step the dialog must close by itself (e.g. the step clicked OK);
    otherwise it is rejected and the test fails, so a test never hangs on it.
    """
    state = {"error": None, "index": 0, "closed": False}

    def fail(dialog, error):
        state["error"] = error
        dialog.reject()

    def check_closed(dialog):
        # Runs later, possibly after exec() returned and the dialog was deleted.
        if not state["closed"] and dialog.isVisible():
            fail(dialog, AssertionError("the dialog did not close after the last step"))

    def drive():
        dialog = QApplication.activeModalWidget()
        if dialog is None:
            QTimer.singleShot(10, drive)
            return
        try:
            steps[state["index"]](dialog)
        except Exception as exc:  # noqa: BLE001 - reported after exec() returns
            fail(dialog, exc)
            return
        state["index"] += 1
        if state["index"] < len(steps):
            QTimer.singleShot(0, drive)
        else:
            QTimer.singleShot(settle_ms, lambda: check_closed(dialog))

    QTimer.singleShot(0, drive)
    open_dialog()
    state["closed"] = True
    if state["error"] is not None:
        raise state["error"]


def editor_for(dialog, label_text):
    """The editor widget next to the form label ``label_text`` (inside its field, if the
    field also holds help text: ``field.editor``)."""
    for form in dialog.findChildren(QFormLayout):
        for row in range(form.rowCount()):
            label = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
            if label and label.widget() and label.widget().text() == label_text:
                field = form.itemAt(row, QFormLayout.ItemRole.FieldRole).widget()
                return getattr(field, "editor", field)
    raise AssertionError(f"no editor labelled {label_text!r}")


def form_labels(dialog) -> list[str]:
    labels = []
    for form in dialog.findChildren(QFormLayout):
        for row in range(form.rowCount()):
            label = form.itemAt(row, QFormLayout.ItemRole.LabelRole)
            if label and label.widget():
                labels.append(label.widget().text())
    return labels


def button(dialog, text) -> QPushButton:
    return next(b for b in dialog.findChildren(QPushButton) if b.text() == text)


def click_ok(dialog):
    """Click OK; a dialog that checks as you type is checked first (as the short typing
    delay would before the user's click), so OK is enabled exactly when the values are valid."""
    if hasattr(dialog, "check_now"):
        dialog.check_now()
    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Ok).click()
