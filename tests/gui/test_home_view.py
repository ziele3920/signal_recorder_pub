"""HomeView: the configurations list, its search, buttons and menu, and the read-only details."""

import json

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest

from src.backend.plugins_manager import PluginsManager
from src.gui.models.presets import DevicePreset, MarkerConfig, RecordingPreset
from src.gui.views.home_view import HomeView, preset_summary

PM = PluginsManager()
SIGNALS = ("add_requested", "edit_requested", "start_requested", "duplicate_requested", "delete_requested",
           "open_folder_requested")


@pytest.fixture
def home(qtbot):
    view = HomeView()
    qtbot.addWidget(view)
    plugins = PM.get_available_device_plugins()
    view.set_plugin_info(
        {p["class_name"]: list(PM.available_streams(p["directory_name"], p["class_name"])) for p in plugins},
        {p["class_name"]: PM.config_schema(p["directory_name"], p["class_name"]) for p in plugins},
        {p["class_name"]: PM.plugin_info(p["directory_name"], p["class_name"]) for p in plugins},
    )
    view.events = []
    for name in SIGNALS:
        getattr(view, name).connect(lambda *args, n=name: view.events.append((n.removesuffix("_requested"), *args)))
    return view


def lab(output_dir="D:/recordings/lab"):
    return RecordingPreset(name="Lab", output_dir=str(output_dir), experiment_path="D:/exp/bh/start.bat",
                           markers=[MarkerConfig(1, "Start"), MarkerConfig(2, "Task")], devices=[
        DevicePreset("muse_s_athena", "MuseSAthena", "Muse", {}, enabled_streams=["EEG", "OPTICS"]),
        DevicePreset("dt9800", "DT9800", "ADC", {"channels": [{"name": "ECG"}, {"name": "RESP"}]}),
        DevicePreset("spectrum_c23", "SpectrumC23Sim", "Sim", {}, enabled=False),
    ])


EMPTY = RecordingPreset(name="Empty", markers=[])


def cards(view):
    return [(c.device_name, c.class_name, c.streams, c.used) for c in view.device_cards]


def test_nothing_selected_allows_only_add(home):
    home.set_presets([])
    assert home.add_button.isEnabled()
    assert not any(b.isEnabled() for b in (home.edit_button, home.more_button, home.start_button))
    assert not home.empty_label.isHidden()
    home.edit_button.click()
    home.start_button.click()
    home.add_button.click()
    assert home.events == [("add",)]


def test_rows_show_a_summary_and_the_device_icons(home):
    home.set_presets([EMPTY, lab()], selected="Lab")
    rows = {home.preset_list.item(i).data(Qt.ItemDataRole.UserRole): home.preset_list.itemWidget(home.preset_list.item(i))
            for i in range(home.preset_list.count())}
    assert rows["Lab"].summary_label.text() == "2 devices · experiment bh"  # Sim is not used
    assert rows["Lab"].icon_names == ["brain-circuit", "cpu"]  # declared by the plugins
    assert rows["Empty"].summary_label.text() == "no device used · no experiment"
    one = RecordingPreset(name="One", devices=[DevicePreset("spectrum_c23", "SpectrumC23Sim", "Sim", {})])
    assert preset_summary(one) == "1 device · no experiment"


def test_details_of_the_selected_configuration(home):
    home.set_presets([EMPTY, lab()], selected="Lab")
    assert home.selected_name() == "Lab" and home.edit_button.isEnabled() and home.start_button.isEnabled()
    assert home.name_label.text() == "Lab"
    assert home.last_session_label.text() == "Not recorded yet"  # no such folder
    assert home.output_dir_label.text() == "D:/recordings/lab"
    assert home.output_format_label.text() == "CSV files"
    assert home.experiment_label.text() == "D:/exp/bh/start.bat"
    assert home.devices_title.text() == "DEVICES · 2 OF 3 USED"  # Sim is not used
    assert home.reset_switches_button.isHidden() and home.run_note.isHidden()  # nothing switched
    assert cards(home) == [
        ("Muse", "MuseSAthena", ["EEG", "OPTICS"], True),
        ("ADC", "DT9800", ["ECG", "RESP"], True),  # streams from its channels table
        ("Sim", "SpectrumC23Sim", ["DATA"], False),  # not used; no streams stored = all
    ]
    muse, _, sim = home.device_cards
    assert muse.body.toolTip().startswith("Muse S Athena headband")  # the plugin's description
    assert sim.body.graphicsEffect() is not None and muse.body.graphicsEffect() is None  # dimmed
    assert [w.text() for w in home.marker_chips.widgets()][1].endswith("&nbsp;&nbsp;Task")

    home.preset_list.setCurrentRow(0)
    assert home.experiment_label.text() == "None" and cards(home) == [] and home.markers_title.isHidden()


def test_the_last_recording_of_this_configuration(home, tmp_path):
    def manifest(stamp, preset, stopped=True):
        files = [f"recording_{stamp}_Muse_EEG.csv", f"recording_{stamp}_markers.csv"]
        for name in files:
            (tmp_path / name).write_text("timestamp\n", encoding="utf-8")
        (tmp_path / f"recording_{stamp}_session.json").write_text(json.dumps({
            "session": {"preset": preset}, "started_at": f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T14:02:00+02:00",
            "stopped_at": "later" if stopped else None, "duration_s": 760.0 if stopped else None,
            "markers_file": files[1], "devices": [{"streams": [{"file": files[0]}]}],
        }), encoding="utf-8")

    manifest("20261018_140200", "Lab")
    manifest("20261019_090000", "Other")  # newer, but another configuration in the same folder
    home.set_presets([lab(tmp_path)], selected="Lab")
    assert home.last_session_label.text() == "Last recorded 18 Oct 2026, 14:02 · 12 min 40 s · 3 files"


def test_search_by_name_or_device(home):
    other = RecordingPreset(name="Sleep study", devices=[DevicePreset("berry_bm1000c", "BerryBM1000C", "Berry", {})])
    home.set_presets([lab(), other], selected="Sleep study")
    home.search_edit.setText("adc")  # a device of Lab
    assert home.visible_names() == ["Lab"] and home.selected_name() == "Lab"
    home.search_edit.setText("SLEEP")
    assert home.visible_names() == ["Sleep study"] and home.selected_name() == "Sleep study"
    home.search_edit.setText("nothing like it")
    assert home.visible_names() == [] and not home.no_match_label.isHidden()
    assert home.selected_name() is None and not home.start_button.isEnabled() and not home.empty_label.isHidden()
    home.search_edit.clear()
    assert home.visible_names() == ["Lab", "Sleep study"] and home.no_match_label.isHidden()


def test_buttons_act_on_the_selection(home):
    home.set_presets([EMPTY, lab()], selected="Lab")
    home.edit_button.click()
    home.start_button.click()
    home.open_folder_button.click()
    assert home.events == [("edit", "Lab"), ("start", "Lab"), ("open_folder", "D:/recordings/lab")]
    home.set_busy(True)  # a start is running
    assert not any(b.isEnabled() for b in (home.add_button, home.edit_button, home.more_button, home.start_button))
    home.set_busy(False)
    assert home.start_button.isEnabled()


def test_the_menu_edits_duplicates_deletes_and_opens_the_folder(home):
    home.set_presets([lab()], selected="Lab")
    menu = home.build_menu("Lab")
    assert [a.text() for a in menu.actions()] == ["Edit", "Duplicate", "Delete", "", "Open output folder"]
    for action in menu.actions():
        action.trigger()
    assert home.events == [("edit", "Lab"), ("duplicate", "Lab"), ("delete", "Lab"),
                           ("open_folder", "D:/recordings/lab")]
    home.set_busy(True)
    assert [a.isEnabled() for a in home.build_menu("Lab").actions() if a.text()] == [False, False, False, True]


def test_double_click_edits_and_enter_starts(home, qtbot):
    home.set_presets([EMPTY, lab()], selected="Lab")
    item = home.preset_list.currentItem()
    home.preset_list.itemDoubleClicked.emit(item)
    QTest.keyClick(home.preset_list, Qt.Key.Key_Return)
    assert home.events == [("edit", "Lab"), ("start", "Lab")]
    home.set_busy(True)
    QTest.keyClick(home.preset_list, Qt.Key.Key_Return)
    assert home.events == [("edit", "Lab"), ("start", "Lab")]


def test_an_unknown_selection_selects_the_first(home):
    home.set_presets([EMPTY, lab()], selected="Gone")
    assert home.selected_name() == "Empty"


def test_a_plugin_without_a_shipped_icon_gets_a_generic_one(home):
    home._plugin_info["SpectrumC23Sim"] = {"icon": "no-such-icon", "description": ""}
    preset = RecordingPreset(name="Sim", devices=[DevicePreset("spectrum_c23", "SpectrumC23Sim", "Sim", {})])
    home.set_presets([preset])
    row = home.preset_list.itemWidget(home.preset_list.item(0))
    assert row.icon_names == ["activity"]


def rows(view):
    return {view.preset_list.item(i).data(Qt.ItemDataRole.UserRole): view.preset_list.itemWidget(view.preset_list.item(i))
            for i in range(view.preset_list.count())}


def test_a_device_switched_off_for_this_run(home):
    home.set_presets([EMPTY, lab()], selected="Lab")
    muse, adc, _ = home.device_cards
    old_row = rows(home)["Lab"]
    assert [c.use_switch.isChecked() for c in home.device_cards] == [True, True, False]  # as configured
    assert [c.state_text() for c in home.device_cards] == ["", "", "not used"]

    adc.use_switch.click()
    assert adc.used is False and adc.state_text() == "off for this run" and not adc.state_chip.isHidden()
    assert adc.body.graphicsEffect() is not None and muse.body.graphicsEffect() is None  # dimmed
    assert home.devices_title.text() == "DEVICES · 1 OF 3 USED"
    assert not home.run_note.isHidden() and not home.reset_switches_button.isHidden()
    assert home.run_switches("Lab") == {"ADC": False}
    assert rows(home)["Lab"].summary_label.text() == "1 device this run · experiment bh"
    assert rows(home)["Lab"].icon_names == ["brain-circuit"]
    assert old_row.isHidden()  # replaced, not drawn under the new row until Qt deletes it

    configured = lab()
    started = home.for_start(configured)
    assert [d.enabled for d in started.devices] == [True, False, False]
    assert [d.enabled for d in configured.devices] == [True, True, False]  # the configuration is not changed
    assert home.events == []  # switching starts nothing and saves nothing


def test_a_not_used_device_switched_on_for_this_run(home):
    home.set_presets([lab()], selected="Lab")
    sim = home.device_cards[2]
    sim.use_switch.click()
    assert sim.used and sim.state_text() == "on for this run" and sim.body.graphicsEffect() is None
    assert home.devices_title.text() == "DEVICES · 3"
    assert [d.enabled for d in home.for_start(lab()).devices] == [True, True, True]
    sim.use_switch.click()  # back as configured: nothing is switched any more
    assert home.run_switches("Lab") == {} and home.reset_switches_button.isHidden()
    assert rows(home)["Lab"].summary_label.text() == "2 devices · experiment bh"


def test_switches_are_kept_per_configuration_until_reset(home):
    other = RecordingPreset(name="Other", devices=[DevicePreset("berry_bm1000c", "BerryBM1000C", "Berry", {})])
    home.set_presets([lab(), other], selected="Lab")
    home.device_cards[0].use_switch.click()  # Muse off
    home.preset_list.setCurrentRow(1)
    assert [c.used for c in home.device_cards] == [True] and home.reset_switches_button.isHidden()
    home.preset_list.setCurrentRow(0)
    assert [c.used for c in home.device_cards] == [False, True, False]

    home.set_presets([lab(), other], selected="Lab")  # e.g. back from a recording or the editor
    assert home.run_switches("Lab") == {"Muse": False}
    assert [c.used for c in home.device_cards] == [False, True, False]

    home.reset_switches_button.click()
    assert home.run_switches("Lab") == {} and [c.used for c in home.device_cards] == [True, True, False]
    assert home.reset_switches_button.isHidden() and home.devices_title.text() == "DEVICES · 2 OF 3 USED"


def test_switches_of_removed_or_changed_devices_are_forgotten(home):
    home.set_presets([lab()], selected="Lab")
    home.device_cards[0].use_switch.click()  # Muse off
    home.device_cards[1].use_switch.click()  # ADC off
    edited = lab()
    edited.devices = [d for d in edited.devices if d.device_name != "Muse"]  # removed in the editor
    edited.devices[0].enabled = False  # ADC now off in the configuration too
    home.set_presets([edited], selected="Lab")
    assert home.run_switches("Lab") == {}
    home.device_cards[0].use_switch.click()  # ADC on for this run
    home.set_presets([EMPTY])  # Lab deleted
    home.set_presets([lab()], selected="Lab")  # a new Lab starts as configured
    assert home.run_switches("Lab") == {}


def test_no_switching_while_a_start_runs(home):
    home.set_presets([lab()], selected="Lab")
    home.device_cards[0].use_switch.click()
    home.set_busy(True)
    assert not any(c.use_switch.isEnabled() for c in home.device_cards)
    assert not home.reset_switches_button.isEnabled()
    home.preset_list.setCurrentRow(0)
    home.set_presets([lab()], selected="Lab")  # rebuilt while busy
    assert not any(c.use_switch.isEnabled() for c in home.device_cards)
    home.set_busy(False)
    assert all(c.use_switch.isEnabled() for c in home.device_cards) and home.reset_switches_button.isEnabled()


def test_the_output_format_shows_the_snirf_group(home):
    home.set_presets([RecordingPreset(name="H5", output_format="hdf5", hdf5_snirf=True),
                      RecordingPreset(name="Plain", output_format="hdf5")], selected="H5")
    assert home.output_format_label.text() == "HDF5 file with SNIRF"
    home.set_presets([RecordingPreset(name="Plain", output_format="hdf5")], selected="Plain")
    assert home.output_format_label.text() == "HDF5 file"
