"""Plugin-declared settings (config_schema / validate_config) and PluginsManager."""

import pytest

from src.backend.plugins_manager import PluginsManager
from tests.helpers import FAKE_MODULE

PM = PluginsManager()
PLUGINS = {p["class_name"]: p["directory_name"] for p in PM.get_available_device_plugins()}

TEMPLATE = "./assets/plugins/devices/spectrum_c23/example_template_new.template"
SIGNAL_FILTERS = {"read_raw_signals": True, "read_haemo_signals": True}

# Settings every device has, after the plugin's own (src/backend/device_settings.py).
COMMON = {"health_check_interval_s": 3.0}

# What "Add Device" stores for a new row (the GUI's hard-coded defaults before H5).
EXPECTED_DEFAULTS = {
    "SpectrumC23Lsl": {**SIGNAL_FILTERS, **COMMON},
    "SpectrumC23Sdk": {"api_host": "localhost", "api_port": 9600, "template_path": TEMPLATE,
                       "calibration_timeout": 120, **SIGNAL_FILTERS, **COMMON},
    "SpectrumC23Sim": {"sampling_rate": 35.0, **SIGNAL_FILTERS, **COMMON},
    "MuseSAthena": {"address": "", "preset": "p1041", **COMMON},
    "DT9800": {"board_name": "", "channel_type": "single_ended", "channels": [
        {"input": 0, "name": "CH0", "min_v": -10.0, "max_v": 10.0,
         "min_value": -10.0, "max_value": 10.0, "fs": 100.0}], **COMMON},
    "BerryBM1000C": {"device": "", "sampling_rate": 200, "adc_waveform": "filtered", "scan_timeout_s": 10.0,
                     **COMMON},
}
SPECTRUM = ["SpectrumC23Lsl", "SpectrumC23Sdk", "SpectrumC23Sim"]


def plugin(class_name):
    return PLUGINS[class_name], class_name


def defaults(class_name) -> dict:
    return {field.key: field.default_value() for field in PM.config_schema(*plugin(class_name))}


def problems(class_name, **changes) -> list[str]:
    config = defaults(class_name)
    config.update(changes)
    return PM.validate_config(*plugin(class_name), config)


def test_devices_cfg_lists_all_plugins():
    assert set(PLUGINS) == set(EXPECTED_DEFAULTS)


@pytest.mark.parametrize("class_name", sorted(EXPECTED_DEFAULTS))
def test_declared_defaults(class_name):
    values = defaults(class_name)
    assert values == EXPECTED_DEFAULTS[class_name]
    assert list(values) == list(EXPECTED_DEFAULTS[class_name])  # form order


@pytest.mark.parametrize("class_name", sorted(EXPECTED_DEFAULTS))
def test_defaults_are_valid(class_name):
    assert problems(class_name) == []


@pytest.mark.parametrize("class_name", SPECTRUM)
def test_spectrum_needs_one_signal_filter(class_name):
    assert problems(class_name, read_raw_signals=False, read_haemo_signals=False) == [
        "At least one of read_raw_signals and read_haemo_signals must be on"]
    assert problems(class_name, read_raw_signals=False) == []
    assert problems(class_name, read_raw_signals="true") == [
        "'read_raw_signals' must be on or off (true/false), not 'true'"]


def test_template_file_must_exist():
    assert problems("SpectrumC23Sdk", template_path="missing.template") == [
        "Template file not found: missing.template"]


def test_sdk_port_type():
    assert problems("SpectrumC23Sdk", api_port="9600") == ["'api_port' must be a whole number, not '9600'"]


def test_simulator_rate():
    assert problems("SpectrumC23Sim", sampling_rate=0.0) == ["sampling_rate must be positive"]
    assert problems("SpectrumC23Sim", sampling_rate=50) == []


def test_muse_preset():
    fields = {field.key: field for field in PM.config_schema(*plugin("MuseSAthena"))}
    assert len(fields["preset"].choices) == 15 and "p1041" in fields["preset"].choices
    assert problems("MuseSAthena", preset="  ") == ["preset must not be empty"]
    assert problems("MuseSAthena", preset="p9999") == []  # free text, as before


ROW = {"input": 0, "name": "CH0", "min_v": -1.0, "max_v": 1.0, "min_value": 0.0, "max_value": 1.0, "fs": 10.0}


@pytest.mark.parametrize(
    "channels, problem",
    [
        ([], "Configure at least one channel"),
        ([ROW, dict(ROW, input=1, name="ch0")], "Channel names must be unique (ignoring case)"),
        ([ROW, dict(ROW, name="CH1")], "Channel input numbers must be unique"),
        ([dict(ROW, name="a/b")], "Channel row 1: name 'a/b' must not contain '/'"),
        ([dict(ROW, name=" ")], "Channel row 1: name '' must not be empty"),
        ([ROW, dict(ROW, input=1, name="X", max_v=-1.0)], "Channel row 2: Max V must be greater than Min V"),
        ([dict(ROW, fs=0.0)], "Channel row 1: fs must be positive"),
        ([dict(ROW, input=-1)], "Channel row 1: Input # must be >= 0"),
        ([{"input": 0}], "Channel row 1 is missing 'name'"),
        ([dict(ROW, min_v="abc")], "Channel row 1: could not convert string to float: 'abc'"),
    ],
)
def test_dt9800_channel_rules(channels, problem):
    assert problems("DT9800", channels=channels) == [problem]


def test_dt9800_other_settings():
    assert problems("DT9800", channel_type="both") == ["channel_type must be one of: single_ended, differential"]
    assert problems("DT9800", channels="CH0") == ["'channels' must be a list of rows"]
    assert PM.validate_config("dt9800", "DT9800", {"board_name": ""}) == ["Configure at least one channel"]


@pytest.mark.parametrize(
    "used, expected_input",
    [([], 0), ([0], 1), ([0, 1], 2), ([1], 0), ([0, 2], 1), ([3, 1, 0], 2)],
)
def test_dt9800_add_channel_takes_the_lowest_free_input(used, expected_input):
    channels = {field.key: field for field in PM.config_schema(*plugin("DT9800"))}["channels"]
    row = channels.make_row([{"input": i} for i in used])
    assert row["input"] == expected_input and row["name"] == f"CH{expected_input}"
    assert {k: v for k, v in row.items() if k not in ("input", "name")} == {
        "min_v": -10.0, "max_v": 10.0, "min_value": -10.0, "max_value": 10.0, "fs": 100.0}


def test_default_call_timeouts():
    from src.plugins.devices.base_device import BaseDevice

    assert PM.call_timeouts(*plugin("SpectrumC23Sim"), defaults("SpectrumC23Sim")) == BaseDevice.CALL_TIMEOUTS
    assert PM.call_timeouts("nope", "Nope", {}) == BaseDevice.CALL_TIMEOUTS  # unloadable: defaults


def test_sdk_calibrate_timeout_follows_its_setting():
    timeouts = PM.call_timeouts(*plugin("SpectrumC23Sdk"), dict(defaults("SpectrumC23Sdk"), calibration_timeout=900))
    assert timeouts["calibrate"] >= 900 + 30
    assert PM.call_timeouts(*plugin("SpectrumC23Sdk"), defaults("SpectrumC23Sdk"))["calibrate"] == 600.0


def test_validate_config_of_unloadable_plugins():
    assert "cannot be loaded" in PM.validate_config("nope", "Nope", {})[0]
    # A full module path must name a BaseDevice subclass.
    assert "is not a BaseDevice subclass" in PM.validate_config("src.naming", "name_problem", {})[0]


def test_full_module_path_plugin_loads():
    device = PM.load_device_plugin(FAKE_MODULE, "FakeDevice", device_name="F", init_kwargs={"channels": 3})
    assert device.device_name == "F" and device.streams["DATA"].channel_names == ["ch0", "ch1", "ch2"]
    assert PM.available_streams(FAKE_MODULE, "FakeDevice") == ("DATA",)
    assert PM.validate_config(FAKE_MODULE, "FakeDevice", {"rate_hz": 0.0}) == ["rate_hz must be positive"]


def test_every_device_has_a_health_check_interval():
    schema = PM.config_schema(*plugin("SpectrumC23Sim"))
    assert schema[-1].key == "health_check_interval_s" and schema[-1].label == "Health check interval [s]"
    assert problems("SpectrumC23Sim", health_check_interval_s=0.0) == [
        "Health check interval must be greater than 0 s"]
    assert problems("SpectrumC23Sim", health_check_interval_s=-1) == [
        "Health check interval must be greater than 0 s"]
    assert len(problems("SpectrumC23Sim", health_check_interval_s="soon")) == 1
    assert problems("DT9800", health_check_interval_s=12) == []
    # Not a constructor argument, so plugins never see it:
    assert PM.call_timeouts(*plugin("SpectrumC23Sim"), defaults("SpectrumC23Sim")) == PM.call_timeouts(
        *plugin("SpectrumC23Sim"), {})


def test_the_health_check_interval_is_set_on_the_device_not_passed_to_it(caplog):
    device = PM.load_device_plugin(FAKE_MODULE, "FakeDevice", device_name="F",
                                   init_kwargs={"channels": 1, "health_check_interval_s": 7.5})
    assert device is not None and device.health_check_interval_s == 7.5
    assert PM.load_device_plugin(FAKE_MODULE, "FakeDevice", init_kwargs={}).health_check_interval_s is None
    odd = PM.load_device_plugin(FAKE_MODULE, "FakeDevice", device_name="G",
                                init_kwargs={"health_check_interval_s": -2})
    assert odd.health_check_interval_s is None and "[G] ignoring invalid health check interval" in caplog.text


def test_a_worker_device_takes_its_interval_from_its_settings():
    import logging
    import multiprocessing
    import queue

    from src.backend.device_proxy import DeviceProxy
    from tests.helpers import fake_spec

    proxy = DeviceProxy(fake_spec("P", health_check_interval_s=4.0), multiprocessing.get_context("spawn"),
                        queue.Queue(), logging.INFO)
    assert proxy.health_check_interval_s == 4.0
