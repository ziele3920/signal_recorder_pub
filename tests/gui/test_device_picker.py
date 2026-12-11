"""Add device: the searchable plugin picker, and the on/off switch of a device card."""

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from src.backend.plugins_manager import PluginsManager
from src.gui.widgets import device_picker
from src.ui_common.widgets.switch import Switch
from tests.gui.qt_helpers import run_modal

PM = PluginsManager()
PLUGINS = PM.get_available_device_plugins()
INFO = {p["class_name"]: PM.plugin_info(p["directory_name"], p["class_name"]) for p in PLUGINS}


@pytest.fixture
def picker(qtbot):
    dialog = device_picker.DevicePickerDialog(None, PLUGINS, INFO)
    qtbot.addWidget(dialog)
    return dialog


def test_every_plugin_with_its_description_and_tag(picker):
    assert picker.visible_names() == [p["class_name"] for p in PLUGINS]
    rows = [picker.plugin_list.itemWidget(picker.plugin_list.item(i)) for i in range(picker.plugin_list.count())]
    tags = {row.name_label.text(): row.tag for row in rows}
    assert tags["SpectrumC23Sim"] == "simulator" and tags["BerryBM1000C"] == "hardware"
    assert all(row.description_label.text() for row in rows)
    assert picker.selected_plugin() == PLUGINS[0] and picker.add_button.isEnabled()


def test_search_by_name_or_description(picker):
    picker.search_edit.setText("pulse")  # in the Berry's description
    assert picker.visible_names() == ["BerryBM1000C"] and picker.selected_plugin()["class_name"] == "BerryBM1000C"
    picker.search_edit.setText("c23")
    assert picker.visible_names() == ["SpectrumC23Lsl", "SpectrumC23Sdk", "SpectrumC23Sim"]
    picker.search_edit.setText("no such device")
    assert picker.visible_names() == [] and picker.selected_plugin() is None and not picker.add_button.isEnabled()


def test_arrow_keys_in_the_search_field_move_the_selection(picker):
    picker.search_edit.setText("c23")
    QTest.keyClick(picker.search_edit, Qt.Key.Key_Down)
    assert picker.selected_plugin()["class_name"] == "SpectrumC23Sdk"
    QTest.keyClick(picker.search_edit, Qt.Key.Key_Up)
    QTest.keyClick(picker.search_edit, Qt.Key.Key_Up)  # stays on the first
    assert picker.selected_plugin()["class_name"] == "SpectrumC23Lsl"


def test_choose_returns_the_pick_or_none(qtbot):
    chosen = []

    def pick_simulator(dialog):
        dialog.search_edit.setText("replays")
        QTest.keyClick(dialog.search_edit, Qt.Key.Key_Return)  # Enter adds

    run_modal(lambda: chosen.append(device_picker.choose_plugin(None, PLUGINS, INFO)), [pick_simulator])
    run_modal(lambda: chosen.append(device_picker.choose_plugin(None, PLUGINS, INFO)), [lambda d: d.reject()])
    assert [c["class_name"] if c else None for c in chosen] == ["SpectrumC23Sim", None]


def test_the_switch_toggles_with_a_click_and_space(qtbot):
    switch = Switch(True)
    qtbot.addWidget(switch)
    switch.show()
    toggles = []
    switch.toggled.connect(toggles.append)
    switch.click()
    QTest.keyClick(switch, Qt.Key.Key_Space)
    assert toggles == [False, True] and switch.isChecked()
    assert switch.sizeHint().width() > switch.sizeHint().height()
    switch.grab()  # paints (on, focused) without errors
