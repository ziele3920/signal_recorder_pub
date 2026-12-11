"""The battery levels shown in the header's device chips."""

import pytest

from src.gui.widgets.battery_status import battery_icon, battery_state, battery_text, battery_tooltip


@pytest.mark.parametrize("percent, state", [(80, ""), (30, ""), (29, "warn"), (15, "warn"), (14, "error"), (0, "error")])
def test_low_levels_are_marked(percent, state):
    assert battery_state(percent) == state


@pytest.mark.parametrize("battery, name", [
    ({"percent": 90}, "battery-full"),
    ({"percent": 50}, "battery-medium"),
    ({"percent": 12}, "battery-low"),
    ({"percent": 12, "charging": True}, "battery-charging"),
])
def test_the_icon_shows_the_level_or_charging(battery, name):
    assert battery_icon(battery) == name


def test_the_text_is_a_rounded_percentage():
    assert battery_text({"percent": 64.4}) == "64 %"


def test_charging_time_left_and_low_levels_in_the_tooltip():
    assert battery_tooltip("C23", {"percent": 87, "charging": False, "minutes_left": 250}) == (
        "C23: 87 %, about 4 h 10 min of operation left")
    assert battery_tooltip("C23b", {"percent": 60, "charging": True, "minutes_to_full": 40}) == (
        "C23b: 60 %, charging, full in 40 min")
    assert battery_tooltip("B", {"percent": 29}) == "B: 29 % (low)"
    assert battery_tooltip("C", {"percent": 14}) == "C: 14 % (very low)"
