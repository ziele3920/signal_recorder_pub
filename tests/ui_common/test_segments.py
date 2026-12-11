"""Segmented buttons and the single toggle, as the recorder's and the viewer's toolbars use them."""
from PyQt6.QtWidgets import QWidget

from src.ui_common.widgets.segments import segments, toggle


def test_one_exclusive_button_per_value(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    group, row = segments(parent, (1, 2, 3), "{} column(s)")
    buttons = [group.button(value) for value in (1, 2, 3)]
    assert [b.text() for b in buttons] == ["1", "2", "3"] and row.count() == 3
    assert [b.property("position") for b in buttons] == ["first", "middle", "last"]
    assert buttons[1].toolTip() == "2 column(s)" and buttons[1].property("role") == "segment"
    buttons[0].click()
    buttons[2].click()
    assert group.checkedId() == 3 and not buttons[0].isChecked()


def test_labels_and_tooltips_of_their_own(qtbot):
    parent = QWidget()
    qtbot.addWidget(parent)
    group, _ = segments(parent, range(2), labels=("Grid", "Stacked"), width=64, tooltips=("A", "B"))
    assert [(group.button(i).text(), group.button(i).toolTip(), group.button(i).width()) for i in range(2)] == [
        ("Grid", "A", 64), ("Stacked", "B", 64)]


def test_a_single_toggle(qtbot):
    button = toggle("Time lines", "Lines at round times", checked=False, width=84)
    qtbot.addWidget(button)
    assert button.isCheckable() and not button.isChecked() and button.property("position") == "single"
    assert button.width() == 84 and button.toolTip() == "Lines at round times"
