"""Toasts: short messages in the corner that fade, or stay when sticky."""

import pytest
from PyQt6.QtCore import QEvent
from PyQt6.QtGui import QEnterEvent
from PyQt6.QtCore import QPointF
from PyQt6.QtWidgets import QWidget

from src.ui_common.widgets.toasts import MAX_TOASTS, Toast, ToastHost


@pytest.fixture
def host(qtbot):
    parent = QWidget()
    parent.resize(1000, 700)
    qtbot.addWidget(parent)
    parent.show()
    yield ToastHost(parent)  # yield: keeps the parent (which owns the host) alive


def test_a_toast_fades_after_its_timeout(host, qtbot):
    toast = host.show_toast("Saved configuration: Lab", kind="success", timeout_ms=50)
    assert (toast.text(), toast.kind, toast.title()) == ("Saved configuration: Lab", "success", "")
    assert toast.title_label.isHidden() and toast.isVisible()
    qtbot.waitUntil(lambda: host.toasts() == [], timeout=2000)
    assert host.isHidden()


def test_a_sticky_toast_stays_until_closed(host, qtbot):
    toast = host.show_toast("Port 8888 is in use", title="C23", sticky=True, timeout_ms=10)
    qtbot.wait(100)
    assert host.toasts() == [toast] and toast.title() == "C23"
    toast.close_button.click()
    assert host.toasts() == []


def test_the_timer_waits_while_the_mouse_is_over_the_toast(host, qtbot):
    toast = host.show_toast("Read me", timeout_ms=60)
    toast.enterEvent(QEnterEvent(QPointF(5, 5), QPointF(5, 5), QPointF(5, 5)))
    qtbot.wait(150)
    assert host.toasts() == [toast]
    toast.leaveEvent(QEvent(QEvent.Type.Leave))
    qtbot.waitUntil(lambda: host.toasts() == [], timeout=2000)


def test_at_most_a_few_toasts_and_sticky_ones_go_last(host):
    sticky = host.show_toast("Notice", sticky=True)
    for index in range(MAX_TOASTS + 2):
        host.show_toast(f"Toast {index}")
    texts = [t.text() for t in host.toasts()]
    assert len(texts) == MAX_TOASTS and texts[0] == "Notice" and sticky in host.toasts()
    assert texts[-1] == f"Toast {MAX_TOASTS + 1}"  # the newest is at the bottom


def test_toasts_sit_in_the_bottom_right_corner(host):
    host.show_toast("Here")
    parent = host.parentWidget()
    geometry = host.geometry()
    assert parent.width() - 30 < geometry.right() <= parent.width()
    assert parent.height() - 30 < geometry.bottom() <= parent.height()
    parent.resize(1200, 800)  # follows the window
    assert 1200 - 30 < host.geometry().right() <= 1200


def test_the_text_can_be_selected_and_kinds_are_checked(host):
    toast = host.show_toast("http://127.0.0.1:8890/v2/toggleMarker", kind="info")
    assert toast.text_label.textInteractionFlags() & toast.text_label.textInteractionFlags().TextSelectableByMouse
    with pytest.raises(ValueError, match="Unknown toast kind"):
        Toast("x", kind="nope")
