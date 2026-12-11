"""The progress panel shown while a session starts, stops, goes back or closes."""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QPushButton, QVBoxLayout, QWidget

from src.gui.widgets.session_progress import STATE_TEXT, STEP_TEXT, WAITING, SessionProgressPanel, format_duration


@pytest.fixture
def window(qtbot):
    parent = QWidget()
    parent.resize(900, 600)
    layout = QVBoxLayout(parent)
    parent.screen_button = QPushButton("Under the panel")
    layout.addWidget(parent.screen_button)
    qtbot.addWidget(parent)
    parent.show()
    parent.panel = SessionProgressPanel(parent, blocks=[parent.screen_button])
    yield parent  # keeps the parent (which owns the panel) alive


def test_every_device_starts_waiting(window):
    panel = window.panel
    panel.open("Starting Lab", ["C23", "Berry"], cancellable=True)
    assert panel.isVisible() and panel.geometry() == window.rect()  # covers the window
    assert panel.title_label.text() == "Starting Lab"
    assert [(name, row.text) for name, row in panel.rows.items()] == [("C23", WAITING), ("Berry", WAITING)]
    assert all(row.mark.isVisibleTo(panel) and not row.spinner.isVisibleTo(panel) for row in panel.rows.values())
    assert panel.cancel_button.isVisibleTo(panel)


def test_steps_show_a_spinner_then_a_tick_or_a_cross(window):
    panel = window.panel
    panel.open("Starting Lab", ["C23", "Berry"], cancellable=True)
    panel.device_step("C23", "connect", "started")
    c23 = panel.rows["C23"]
    assert c23.text == "Connecting…" and c23.spinner.isVisibleTo(panel) and not c23.mark.isVisibleTo(panel)
    panel.device_step("Berry", "connect", "done")
    assert panel.rows["Berry"].text == "Connected" and panel.rows["Berry"].mark.isVisibleTo(panel)
    panel.device_step("C23", "connect", "failed")
    assert c23.text == "Could not connect" and c23.step_label.property("state") == "error"
    panel.device_step("Unknown", "connect", "started")  # a device not listed is ignored


def test_the_time_counts_while_a_step_runs_and_stops_when_it_ends(window):
    panel = window.panel
    panel.open("Starting Lab", ["C23"], cancellable=False)
    row = panel.rows["C23"]
    assert row.time_label.text() == ""  # nothing started yet
    row.started_at -= 18  # as if the panel opened 18 s ago
    panel.device_step("C23", "connect", "started")
    assert row.time_label.text() == "0:18"
    row.started_at -= 5
    panel._tick()
    assert row.time_label.text() == "0:23"  # still counting
    panel.device_step("C23", "connect", "done")
    row.started_at -= 60
    panel._tick()
    assert row.time_label.text() == "1:23"  # the time it took, no longer counting from now
    assert format_duration(3725) == "62:05"


def test_cancel_once_and_esc_cancels_too(window, qtbot):
    panel = window.panel
    cancelled = []
    panel.cancel_requested.connect(lambda: cancelled.append(True))
    panel.open("Starting Lab", ["C23"], cancellable=True)
    QTest.keyClick(panel, Qt.Key.Key_Escape)
    assert cancelled == [True]
    assert not panel.cancel_button.isEnabled() and panel.cancel_button.text() == "Cancelling…"
    panel.cancel_button.click()
    assert cancelled == [True]  # once


def test_stopping_cannot_be_cancelled(window):
    panel = window.panel
    cancelled = []
    panel.cancel_requested.connect(lambda: cancelled.append(True))
    panel.open("Stopping the recording", ["C23"], cancellable=False)
    assert not panel.cancel_button.isVisibleTo(panel)
    QTest.keyClick(panel, Qt.Key.Key_Escape)
    assert cancelled == []


def test_the_screens_underneath_take_no_input_while_it_is_shown(window):
    panel = window.panel
    panel.open("Starting Lab", ["C23"], cancellable=True)
    assert not window.screen_button.isEnabled()
    panel.open("Starting Lab", ["C23", "Berry"], cancellable=True)  # opened again: still blocked, rows replaced
    assert list(panel.rows) == ["C23", "Berry"]
    panel.close_panel()
    assert window.screen_button.isEnabled() and panel.isHidden()


def test_the_state_line_and_every_step_has_words(window):
    panel = window.panel
    panel.open("Starting Lab", [], cancellable=True)
    panel.set_state("connecting")
    assert panel.state_label.text() == STATE_TEXT["connecting"] == "Connecting to the devices…"
    steps = {step for step, _ in STEP_TEXT}
    assert steps == {"connect", "calibrate", "start", "stop", "disconnect"}
    assert all((step, status) in STEP_TEXT for step in steps for status in ("started", "done", "failed"))
