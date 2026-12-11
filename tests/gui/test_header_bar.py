"""The header bar: where you are, the session state, elapsed time and device chips."""

import pytest

from src.gui.widgets.header_bar import STATE_LOOK, HeaderBar, format_elapsed
from src.ui_common import theme


@pytest.fixture
def header(qtbot):
    bar = HeaderBar()
    qtbot.addWidget(bar)
    return bar


def test_the_location_marks_the_current_place(header):
    header.set_location("Configurations", "Edit configuration")
    assert header.location() == ("Configurations", "Edit configuration")
    labels = [w for w in header._location.findChildren(type(header.state_pill)) if w.text()]
    assert [(w.text(), w.property("role")) for w in labels] == [
        ("Configurations", "crumb"), ("Edit configuration", "crumb-current")]
    header.set_location("Configurations")
    header.repaint()  # the old crumbs are deleted later; the location is replaced at once
    assert header.location() == ("Configurations",)


@pytest.mark.parametrize("state", list(STATE_LOOK))
def test_every_session_state_has_a_pill(header, state):
    header.set_state(state)
    text, look = STATE_LOOK[state]
    assert header.state_pill.text() == text and header.state_pill.property("state") == look
    assert header.state == state


def test_recording_and_paused_are_not_shown_by_colour_alone(header):
    assert STATE_LOOK["recording"] == ("● REC", "rec")
    assert STATE_LOOK["paused"][0].endswith("Paused")


@pytest.mark.parametrize("seconds, text", [(0, "00:00:00"), (59.9, "00:00:59"), (61, "00:01:01"), (3725, "01:02:05")])
def test_elapsed_time(seconds, text):
    assert format_elapsed(seconds) == text


def test_elapsed_time_is_hidden_outside_a_recording(header):
    assert header.elapsed_label.isHidden()
    header.set_elapsed(61)
    assert not header.elapsed_label.isHidden() and header.elapsed_label.text() == "00:01:01"
    header.set_elapsed(None)
    assert header.elapsed_label.isHidden()


def test_one_chip_per_device_with_its_battery(header):
    header.set_devices([
        {"name": "C23", "battery": {"percent": 82, "charging": False, "minutes_left": 300}},
        {"name": "Sim", "battery": None},
    ])
    assert list(header.chips) == ["C23", "Sim"]
    c23, sim = header.chips["C23"], header.chips["Sim"]
    assert c23.battery_label.text() == "82 %" and c23.battery_label.property("role") == "muted"
    assert c23.toolTip().splitlines() == ["C23", "Battery: 82 %, about 5 h 0 min of operation left"]
    assert sim.battery_label.isHidden() and sim.toolTip() == "Sim"

    header.set_devices([{"name": "C23", "battery": {"percent": 9}}])  # updated in place, Sim gone
    assert list(header.chips) == ["C23"] and header.chips["C23"] is c23
    assert c23.battery_label.text() == "9 %" and c23.battery_label.property("state") == "error"
    header.set_devices([])
    assert header.chips == {} and header._chips_box.isHidden()


def test_the_header_uses_the_theme(header):
    assert header.objectName() == "headerBar" and "QFrame#headerBar" in theme.build_stylesheet()
    assert header.elapsed_label.font().featureValue(theme.QFont.Tag("tnum")) == 1  # digits don't jitter


def test_rec_pulses_while_recording(header, qtbot):
    header.set_state("recording")
    states = set()
    for _ in range(3):
        header._pulse()
        states.add(header.state_pill.property("state"))
    assert states == {"rec", "rec-dim"} and header._pulse_timer.isActive()
    header.set_state("paused")
    assert not header._pulse_timer.isActive() and header.state_pill.property("state") == "warn"


def test_pause_resume_and_stop_while_recording(header):
    assert header.pause_button.isHidden() and header.stop_button.isHidden()
    header.set_session_controls(True)
    assert not header.pause_button.isHidden() and header.pause_button.text() == "Pause"
    assert header.stop_button.property("role") == "danger" and header.stop_button.property("large") is True
    header.set_session_controls(True, paused=True)
    assert header.pause_button.text() == "Resume" and header.pause_button.property("role") == "primary"
    header.set_session_controls(False)
    assert header.pause_button.isHidden() and header.stop_button.isHidden()


def test_a_chip_shows_the_device_health(header):
    from src.gui.services.device_health import DeviceHealth

    header.set_devices([{"name": "Berry", "battery": {"percent": 41}}],
                       {"Berry": DeviceHealth("reconnecting", "reconnecting · attempt 2", ["PPG: 0 Hz of 200 Hz"])})
    chip = header.chips["Berry"]
    assert chip.status_dot.property("state") == "error" and chip.property("health") == "reconnecting"
    assert chip.status_label.text() == "reconnecting · attempt 2" and not chip.status_label.isHidden()
    assert chip.toolTip().splitlines() == ["Berry: reconnecting · attempt 2", "PPG: 0 Hz of 200 Hz", "Battery: 41 %"]
    header.set_devices([{"name": "Berry"}], {"Berry": DeviceHealth("slow", "PPG slow 45 %")})
    assert chip.status_dot.property("state") == "warn" and chip.status_label.text() == "PPG slow 45 %"
    header.set_devices([{"name": "Berry"}])  # no health given: ok
    assert chip.status_dot.property("state") == "ok" and chip.status_label.isHidden()
