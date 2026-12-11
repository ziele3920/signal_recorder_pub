"""How plugins present themselves in the GUI: description, icon, simulator (BaseDevice class attributes)."""

from pathlib import Path

import pytest

from src.backend.plugins_manager import PluginsManager

PM = PluginsManager()
PLUGINS = PM.get_available_device_plugins()
ICONS = Path("src/ui_common/assets/icons")


@pytest.mark.parametrize("plugin", PLUGINS, ids=[p["class_name"] for p in PLUGINS])
def test_every_plugin_says_what_it_records_with_a_shipped_icon(plugin):
    info = PM.plugin_info(plugin["directory_name"], plugin["class_name"])
    assert set(info) == {"description", "icon", "simulator"}
    assert 20 <= len(info["description"]) <= 110 and "\n" not in info["description"]
    assert (ICONS / f"{info['icon']}.svg").is_file()


def test_only_the_simulator_needs_no_hardware():
    simulators = [p["class_name"] for p in PLUGINS if PM.plugin_info(p["directory_name"], p["class_name"])["simulator"]]
    assert simulators == ["SpectrumC23Sim"]


def test_a_plugin_that_cannot_be_loaded_gets_the_defaults(caplog):
    assert PM.plugin_info("no_such_dir", "Nothing") == {"description": "", "icon": "activity", "simulator": False}
    assert "Failed to read the description of Nothing" in caplog.text
