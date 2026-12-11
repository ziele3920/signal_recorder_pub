"""ConfigView (the configuration editor): device cards, markers, plugin-declared settings, the
Configure popup with live checks, saving; and the start checks (preset_check) on what it edits."""

import pytest
from PyQt6.QtCore import QLocale
from PyQt6.QtWidgets import QCheckBox, QComboBox, QDoubleSpinBox, QLineEdit, QSpinBox, QTableWidget

import src.gui.views.config_view as cv
from src.gui.models.presets import MarkerConfig, RecordingPreset
from src.gui.services.preset_check import start_problem
from src.gui.views.device_settings_dialog import STREAM_PROBLEM, CompactDoubleSpinBox
from src.backend.plugins_manager import PluginsManager
from tests.gui.qt_helpers import button, click_ok, editor_for, form_labels, run_modal
from tests.helpers import FAKE_MODULE
from tests.test_plugin_settings import COMMON, EXPECTED_DEFAULTS

PM = PluginsManager()
PLUGINS = PM.get_available_device_plugins() + [{"directory_name": FAKE_MODULE, "class_name": "FakeDevice"}]


class Popups:
    """Captures the messages (dialogs.inform) instead of showing them: errors and warnings."""

    def __init__(self):
        self.warnings = []
        self.criticals = []


@pytest.fixture
def popups(monkeypatch):
    captured = Popups()

    def inform(parent, title, text, *, kind="warning", details=None):
        (captured.criticals if kind == "error" else captured.warnings).append((title, text))

    monkeypatch.setattr(cv.dialogs, "inform", inform)
    return captured


@pytest.fixture
def view(qtbot, popups, monkeypatch):
    widget = cv.ConfigView()
    qtbot.addWidget(widget)
    widget.set_plugins(PLUGINS)
    widget.set_stream_options({
        p["class_name"]: list(PM.available_streams(p["directory_name"], p["class_name"])) for p in PLUGINS})
    widget.set_config_schemas({
        p["class_name"]: PM.config_schema(p["directory_name"], p["class_name"]) for p in PLUGINS})
    widget.set_plugin_info({p["class_name"]: PM.plugin_info(p["directory_name"], p["class_name"]) for p in PLUGINS})
    widget.set_config_validator(PM.validate_config)
    widget.saved = []
    widget.save_requested.connect(lambda preset, original: widget.saved.append((preset, original)))
    widget.dirty = []
    widget.dirty_changed.connect(widget.dirty.append)

    def add(class_name):
        chosen = next(p for p in PLUGINS if p["class_name"] == class_name)
        monkeypatch.setattr(cv.device_picker, "choose_plugin", lambda *a, **k: chosen)
        widget._add_device()
        return widget.device_rows[-1]

    widget.add = add
    return widget


def start_check(view):
    """What would stop the edited configuration from starting (None: it starts)."""
    return start_problem(view.current_preset("P"), PM.validate_config)


def names(view):
    return [row.name() for row in view.device_rows]


def add_row(view, name, enabled=True, **kwargs):
    kwargs = kwargs or {"sampling_rate": 35.0, "read_raw_signals": True, "read_haemo_signals": True}
    return view._append_device_row(cv.DevicePreset("spectrum_c23", "SpectrumC23Sim", name, kwargs,
                                                   enabled=enabled, enabled_streams=["DATA"]))


def streams_text(row):
    return ", ".join(row.streams())


SUMMARY = {"MuseSAthena": "EEG, ACCGYRO, OPTICS", "DT9800": "CH0", "BerryBM1000C": "PPG, VITALS"}


@pytest.mark.parametrize("class_name", sorted(EXPECTED_DEFAULTS))
def test_add_device_seeds_the_declared_defaults(view, class_name):
    row = view.add(class_name)
    assert row.kwargs_data == EXPECTED_DEFAULTS[class_name]
    assert streams_text(row) == SUMMARY.get(class_name, "DATA")
    assert [w.text() for w in row.chips.widgets()] == row.streams()


def test_add_device_picks_a_free_name(view):
    for _ in range(3):
        view.add("SpectrumC23Sim")
    assert names(view) == ["SpectrumC23Sim", "SpectrumC23Sim-2", "SpectrumC23Sim-3"]
    view.device_rows[0].name_edit.setText("Sim")
    view.add("SpectrumC23Sim")
    assert names(view)[-1] == "SpectrumC23Sim"


def test_add_device_cancelled_adds_nothing(view, monkeypatch):
    monkeypatch.setattr(cv.device_picker, "choose_plugin", lambda *a, **k: None)
    view._add_device()
    assert view.device_rows == [] and not view.no_devices_label.isHidden()


def test_a_device_card_switches_renames_configures_and_removes(view):
    row = add_row(view, "Sim")
    assert row.use_switch.isChecked() and row.body.graphicsEffect() is None
    assert row.type_label.text() == "SpectrumC23Sim" and row.type_label.toolTip().startswith("Replays")
    row.use_switch.click()  # not used
    assert view.current_preset().devices[0].enabled is False and row.body.graphicsEffect() is not None
    row.name_edit.setText("Lab sim")
    assert view.current_preset().devices[0].device_name == "Lab sim"
    assert view.devices_title.text() == "DEVICES · 1"
    row.remove_button.click()
    assert view.device_rows == [] and view.current_preset().devices == [] and view.devices_title.text() == "DEVICES · 0"


@pytest.mark.parametrize(
    "row_names, title, text",
    [
        (["Sim", "Sim"], "Duplicate device name", "Device rows 1 ('Sim') and 2 ('Sim') have the same name"),
        (["sim", "SIM"], "Duplicate device name", "Device rows 1 ('sim') and 2 ('SIM')"),
        (["Sim", "  Sim  "], "Duplicate device name", "Device rows 1 ('Sim') and 2 ('Sim')"),
        (["Sim/1"], "Invalid device name", "Device row 1: the name 'Sim/1' must not contain '/'."),
        ([""], "Invalid device name", "Device row 1: the name '' must not be empty."),
    ],
)
def test_start_is_blocked_by_bad_names(view, row_names, title, text):
    for name in row_names:
        add_row(view, name)
    problem_title, problem = start_check(view)
    assert problem_title == title and text in problem, problem


def test_disabled_duplicate_does_not_block_start(view):
    add_row(view, "Sim")
    add_row(view, "Sim", enabled=False)
    assert start_check(view) is None


def test_no_enabled_device_blocks_start(view):
    add_row(view, "Sim", enabled=False)
    assert start_check(view) == ("No device", "Switch on at least one device before starting.")


def test_start_reports_settings_the_plugin_rejects(view):
    row = add_row(view, "Sim", sampling_rate=35.0, read_raw_signals="yes", read_haemo_signals=True, legacy=7)
    title, text = start_check(view)
    assert title == "Invalid device settings"
    assert "Device row 1 (Sim):" in text and "'read_raw_signals' must be on or off (true/false), not 'yes'" in text

    def check_and_accept(dialog):
        raw = editor_for(dialog, "read_raw_signals")
        assert isinstance(raw, QCheckBox) and raw.isChecked()  # wrong-typed value -> default
        assert isinstance(editor_for(dialog, "legacy"), QSpinBox)  # undeclared setting kept
        assert dialog.problems() == [] and dialog.ok_button.isEnabled()
        click_ok(dialog)

    run_modal(lambda: view._open_config_dialog(row), [check_and_accept])
    assert row.kwargs_data == {"sampling_rate": 35.0, "read_raw_signals": True,
                               "read_haemo_signals": True, **COMMON, "legacy": 7}
    assert start_check(view) is None


def expect_problem(text):
    """The popup stayed open after OK and lists ``text``, with OK disabled."""
    def step(dialog):
        assert dialog.isVisible(), "the popup closed despite the problem"
        assert any(text in problem for problem in dialog.problems()), dialog.problems()
        assert not dialog.ok_button.isEnabled() and dialog.problems_box.isVisibleTo(dialog)
        assert text in dialog.problems_label.text()
    return step


def test_dt9800_popup(view, popups):
    row = view.add("DT9800")

    def table(dialog):
        return dialog.findChildren(QTableWidget)[0]

    def add_channel_with_duplicate_name(dialog):
        grid = table(dialog)
        headers = [grid.horizontalHeaderItem(c).text() for c in range(grid.columnCount())]
        assert headers == ["Input #", "Name", "Min V", "Max V", "Min value", "Max value", "fs [Hz]"]
        button(dialog, "Add channel").click()
        assert grid.rowCount() == 2 and grid.item(1, 0).text() == "1" and grid.item(1, 1).text() == "CH1"
        assert form_labels(dialog) == ["board_name", "channel_type", "Health check interval [s]"]
        grid.item(1, 1).setText("ch0")
        click_ok(dialog)

    def bad_character(dialog):
        table(dialog).item(1, 1).setText("CH1/raw")
        click_ok(dialog)

    def bad_number(dialog):
        table(dialog).item(1, 1).setText("CH1")
        table(dialog).item(1, 2).setText("abc")
        click_ok(dialog)

    def bad_channel_type(dialog):
        table(dialog).item(1, 2).setText("-5")
        combo = editor_for(dialog, "channel_type")
        assert [combo.itemText(i) for i in range(combo.count())] == ["single_ended", "differential"]
        combo.setCurrentText("both")
        click_ok(dialog)

    def fix_and_accept(dialog):
        editor_for(dialog, "channel_type").setCurrentText("differential")
        click_ok(dialog)

    run_modal(lambda: view._open_config_dialog(row), [
        add_channel_with_duplicate_name, expect_problem("Channel names must be unique (ignoring case)"),
        bad_character, expect_problem("Channel row 2: name 'CH1/raw' must not contain '/'"),
        bad_number, expect_problem("Channels / Streams: Row 2, 'Min V': 'abc' is not a number"),
        bad_channel_type, expect_problem("channel_type must be one of: single_ended, differential"),
        fix_and_accept,
    ])
    assert popups.criticals == []  # problems are shown in the popup, not in message boxes
    assert row.kwargs_data["channel_type"] == "differential"
    assert row.kwargs_data["channels"][1] == {
        "input": 1, "name": "CH1", "min_v": -5.0, "max_v": 10.0, "min_value": -10.0, "max_value": 10.0, "fs": 100.0}
    assert streams_text(row) == "CH0, CH1"


def test_simulator_popup(view):
    row = view.add("SpectrumC23Sim")

    def both_filters_off(dialog):
        assert [c.text() for c in dialog.findChildren(QCheckBox) if c.text()] == ["DATA"]
        assert form_labels(dialog) == [
            "sampling_rate", "read_raw_signals", "read_haemo_signals", "Health check interval [s]"]
        editor_for(dialog, "read_raw_signals").setChecked(False)
        editor_for(dialog, "read_haemo_signals").setChecked(False)
        assert "760/850" in editor_for(dialog, "read_raw_signals").toolTip()
        click_ok(dialog)

    def zero_rate(dialog):
        editor_for(dialog, "read_haemo_signals").setChecked(True)
        rate = editor_for(dialog, "sampling_rate")
        assert isinstance(rate, QDoubleSpinBox)
        rate.setValue(0.0)
        click_ok(dialog)

    def fix(dialog):
        editor_for(dialog, "sampling_rate").setValue(50.0)
        click_ok(dialog)

    run_modal(lambda: view._open_config_dialog(row), [
        both_filters_off,
        expect_problem("At least one of read_raw_signals and read_haemo_signals must be on"),
        zero_rate, expect_problem("sampling_rate must be positive"),
        fix,
    ])
    assert row.kwargs_data == {
        "sampling_rate": 50.0, "read_raw_signals": False, "read_haemo_signals": True, **COMMON}


def test_problems_appear_as_you_type_and_clear_when_fixed(view, qtbot):
    row = view.add("SpectrumC23Sim")
    seen = {}

    def type_and_wait(dialog):
        rate = editor_for(dialog, "sampling_rate")
        rate.setValue(0.0)
        qtbot.waitUntil(lambda: not dialog.ok_button.isEnabled(), timeout=2000)  # without pressing OK
        seen["while wrong"] = dialog.problems()
        rate.setValue(25.0)
        qtbot.waitUntil(lambda: dialog.ok_button.isEnabled(), timeout=2000)
        seen["fixed"] = (dialog.problems(), dialog.problems_box.isVisibleTo(dialog))
        click_ok(dialog)

    run_modal(lambda: view._open_config_dialog(row), [type_and_wait])
    assert seen == {"while wrong": ["sampling_rate must be positive"], "fixed": ([], False)}
    assert row.kwargs_data["sampling_rate"] == 25.0


def test_each_setting_shows_its_help(view):
    row = view.add("SpectrumC23Sim")

    def check(dialog):
        field = editor_for(dialog, "read_raw_signals").parentWidget()
        helps = [label.text() for label in field.findChildren(cv.QWidget) if label.property("role") == "help"]
        assert len(helps) == 1 and "760/850" in helps[0]
        dialog.reject()

    run_modal(lambda: view._open_config_dialog(row), [check])


def test_muse_popup(view):
    row = view.add("MuseSAthena")

    def empty_preset(dialog):
        streams = [c.text() for c in dialog.findChildren(QCheckBox) if c.text()]
        assert streams == ["EEG", "ACCGYRO", "OPTICS"]
        combo = editor_for(dialog, "preset")
        assert isinstance(combo, QComboBox) and combo.count() == 15 and combo.currentText() == "p1041"
        combo.setCurrentText("")
        click_ok(dialog)

    def free_text_preset(dialog):
        editor_for(dialog, "preset").setCurrentText("p9999")
        next(c for c in dialog.findChildren(QCheckBox) if c.text() == "OPTICS").setChecked(False)
        click_ok(dialog)

    run_modal(lambda: view._open_config_dialog(row), [
        empty_preset, expect_problem("preset must not be empty"), free_text_preset])
    assert row.kwargs_data == {"address": "", "preset": "p9999", **COMMON}
    assert row.enabled_streams == ["EEG", "ACCGYRO"]
    assert streams_text(row) == "EEG, ACCGYRO"


def test_a_new_plugin_needs_no_gui_code(view):
    """FakeDevice is unknown to ConfigView: its declared settings still render and are checked."""
    row = view.add("FakeDevice")
    assert row.kwargs_data == {
        "rate_hz": 100.0, "channels": 2, "needs_calibration": False, "crash_marker": "", **COMMON}

    def check_editors(dialog):
        assert isinstance(editor_for(dialog, "rate_hz"), QDoubleSpinBox)
        assert isinstance(editor_for(dialog, "channels"), QSpinBox)
        assert isinstance(editor_for(dialog, "needs_calibration"), QCheckBox)
        assert isinstance(editor_for(dialog, "crash_marker"), QLineEdit)
        assert editor_for(dialog, "rate_hz").toolTip() == "Samples per second"
        editor_for(dialog, "rate_hz").setValue(0.0)
        click_ok(dialog)

    def fix(dialog):
        editor_for(dialog, "rate_hz").setValue(25.0)
        editor_for(dialog, "channels").setValue(4)
        click_ok(dialog)

    run_modal(lambda: view._open_config_dialog(row), [
        check_editors, expect_problem("rate_hz must be positive"), fix])
    assert row.kwargs_data["rate_hz"] == 25.0 and row.kwargs_data["channels"] == 4


def test_every_device_has_its_own_health_check_interval(view):
    quick, patient = view.add("SpectrumC23Sim"), view.add("SpectrumC23Sim")
    label = "Health check interval [s]"

    def zero(dialog):
        interval = editor_for(dialog, label)
        assert isinstance(interval, QDoubleSpinBox) and interval.value() == 3.0
        assert "reported stalled" in interval.toolTip()
        interval.setValue(0.0)
        click_ok(dialog)

    def ten(dialog):
        editor_for(dialog, label).setValue(10.0)
        click_ok(dialog)

    run_modal(lambda: view._open_config_dialog(patient), [
        zero, expect_problem("Health check interval must be greater than 0 s"), ten])
    assert quick.kwargs_data["health_check_interval_s"] == 3.0
    assert patient.kwargs_data["health_check_interval_s"] == 10.0
    devices = view.current_preset().devices
    assert [d.init_kwargs["health_check_interval_s"] for d in devices] == [3.0, 10.0]


def test_cancel_keeps_the_settings(view):
    row = view.add("SpectrumC23Sim")
    before = dict(row.kwargs_data)

    def change_and_cancel(dialog):
        editor_for(dialog, "sampling_rate").setValue(99.0)
        dialog.reject()

    run_modal(lambda: view._open_config_dialog(row), [change_and_cancel])
    assert row.kwargs_data == before


def test_numbers_are_shown_without_trailing_zeros(qtbot):
    spin = CompactDoubleSpinBox()
    qtbot.addWidget(spin)
    spin.setLocale(QLocale.c())
    spin.setDecimals(6)
    spin.setRange(-100, 100)
    assert [spin.textFromValue(v) for v in (10.0, 0.25, -3.5, 0.000001)] == ["10", "0.25", "-3.5", "0.000001"]
    spin.setValue(1.125)
    assert spin.value() == 1.125


def test_the_experiment_is_a_session_setting(view, tmp_path, monkeypatch):
    assert view.experiment_edit.text() == "" and view.experiment_edit.placeholderText() == "None"
    launcher = tmp_path / "start.bat"
    launcher.write_text("@echo off\r\n", encoding="utf-8")
    monkeypatch.setattr(cv.QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (str(launcher), "")))
    view._browse_experiment()
    add_row(view, "Sim")

    assert view.current_preset().experiment_path == str(launcher) and start_check(view) is None

    launcher.unlink()
    title, text = start_check(view)  # a missing experiment blocks the start
    assert title == "Experiment not found" and "does not exist" in text

    view.experiment_none_button.click()
    assert view.current_preset().experiment_path == "" and start_check(view) is None

    view.load_preset(RecordingPreset(name="X", experiment_path="D:/e/start.bat"))
    assert view.experiment_edit.text() == "D:/e/start.bat"


def test_markers_with_their_keys(view):
    view.load_preset(RecordingPreset(name="M", markers=[MarkerConfig(1, "Start"), MarkerConfig(9, "End")]))
    assert [(r.number, r.name(), r.key) for r in view.marker_rows] == [(1, "Start", "1"), (9, "End", "9")]
    view.add_marker_button.click()  # the next number; 10 has no key
    assert (view.marker_rows[-1].number, view.marker_rows[-1].key) == (10, "")
    view.marker_rows[0].name_edit.setText("")  # an empty name is the number
    view.marker_rows[1].remove_button.click()
    assert [(m.number, m.name) for m in view.current_preset().markers] == [(1, "1"), (10, "10")]
    assert view.markers_title.text() == "MARKERS · 2"
    view.reset_markers_button.click()
    assert [(m.number, m.name) for m in view.current_preset().markers] == [(n, str(n)) for n in range(1, 6)]


def test_the_editor_edits_one_configuration(view, popups):
    lab = RecordingPreset(name="Lab", output_dir="D:/data")
    view.edit_preset(lab, "Lab", ["Lab", "Other"])
    assert view.title() == "Edit configuration" and view.name_edit.text() == "Lab"
    assert not view.delete_button.isHidden() and not view.has_unsaved_changes()

    view.output_dir_edit.setText("D:/elsewhere")
    assert view.has_unsaved_changes()
    view.save_button.click()
    ((saved, original),) = view.saved
    assert (saved.name, saved.output_dir, original) == ("Lab", "D:/elsewhere", "Lab")

    view.name_edit.setText(" other ")  # another configuration's name, ignoring case and spaces
    view.save_button.click()
    assert popups.warnings[-1][0] == "Name already used" and len(view.saved) == 1
    view.name_edit.setText("")
    view.save_button.click()
    assert popups.warnings[-1][0] == "Name missing" and len(view.saved) == 1
    view.name_edit.setText("Lab 2")  # a rename
    view.save_button.click()
    assert (view.saved[-1][0].name, view.saved[-1][1]) == ("Lab 2", "Lab")

    deleted, cancelled = [], []
    view.delete_requested.connect(deleted.append)
    view.cancel_requested.connect(lambda: cancelled.append(True))
    view.delete_button.click()
    view.cancel_button.click()
    assert deleted == ["Lab"] and cancelled == [True]


def test_unsaved_changes_are_announced(view):
    view.edit_preset(RecordingPreset(name="Lab", output_dir="D:/data"), "Lab", ["Lab"])
    assert view.dirty == []  # opening is no change
    view.output_dir_edit.setText("D:/other")
    row = add_row(view, "Sim")
    assert view.dirty == [True]  # once, not per edit
    row.remove_button.click()
    view.output_dir_edit.setText("D:/data")  # back to how it was
    assert view.dirty == [True, False]
    view.marker_rows[0].name_edit.setText("Go")
    view.mark_saved()
    assert view.dirty == [True, False, True, False]


def test_a_new_configuration(view):
    view.edit_preset(RecordingPreset(name=""), None, ["Lab"])
    assert view.title() == "New configuration" and view.name_edit.text() == ""
    assert view.delete_button.isHidden() and not view.has_unsaved_changes()
    view.add("SpectrumC23Sim")
    assert view.has_unsaved_changes()


def test_every_device_keeps_a_stream_ticked(view):
    row = view.add("MuseSAthena")

    def untick_all(dialog):
        for checkbox in dialog.findChildren(QCheckBox):
            if checkbox.text() in ("EEG", "ACCGYRO", "OPTICS"):
                checkbox.setChecked(False)
        click_ok(dialog)

    def tick_one(dialog):
        next(c for c in dialog.findChildren(QCheckBox) if c.text() == "EEG").setChecked(True)
        click_ok(dialog)

    run_modal(lambda: view._open_config_dialog(row), [untick_all, expect_problem(STREAM_PROBLEM), tick_one])
    assert row.enabled_streams == ["EEG"]


def test_the_output_format_is_a_session_setting_with_its_explanation(view):
    view.edit_preset(RecordingPreset(name="X"), "X", [])
    combo = view.output_format_combo
    assert [combo.itemText(i) for i in range(combo.count())] == ["CSV files", "XDF file", "HDF5 file"]
    assert view.current_preset().output_format == "csv" and "One CSV file per stream" in view.output_format_help.text()
    combo.setCurrentIndex(combo.findData("xdf"))
    assert view.current_preset().output_format == "xdf" and "One .xdf file" in view.output_format_help.text()
    assert view.has_unsaved_changes()
    combo.setCurrentIndex(combo.findData("hdf5"))  # its comment: XDF while recording, HDF5 built at Stop
    help_text = view.output_format_help.text()
    assert "Recorded as an XDF file" in help_text and "When Stop is clicked" in help_text
    assert "the .xdf is kept" in help_text and view.current_preset().output_format == "hdf5"
    view.edit_preset(RecordingPreset(name="X", output_format="xdf"), "X", [])
    assert combo.currentData() == "xdf" and not view.has_unsaved_changes()


def test_the_snirf_group_is_an_hdf5_choice(view):
    view.edit_preset(RecordingPreset(name="X", output_format="csv"), "X", [])
    combo, check = view.output_format_combo, view.snirf_check
    assert check.isHidden() and not view.current_preset().hdf5_snirf
    combo.setCurrentIndex(combo.findData("hdf5"))
    assert not check.isHidden() and "Add a SNIRF group: the .h5 also becomes a SNIRF file" in view.output_format_help.text()
    check.setChecked(True)
    assert view.current_preset().hdf5_snirf and view.has_unsaved_changes()
    view.edit_preset(RecordingPreset(name="X", output_format="hdf5", hdf5_snirf=True), "X", [])
    assert check.isChecked() and not check.isHidden() and not view.has_unsaved_changes()
