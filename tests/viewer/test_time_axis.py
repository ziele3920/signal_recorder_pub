"""Time from the session's start on the plots' axis: labels and tick steps people count in."""
import pytest

from src.viewer.time_axis import ElapsedAxisItem, format_elapsed, tick_step


@pytest.mark.parametrize("seconds, step, text", [
    (0, 1, "00:00"), (135, 1, "02:15"), (3735, 1, "1:02:15"), (-5, 1, "-00:05"), (135.46, 0.1, "02:15.5"),
    (0.04, 0.01, "00:00.04"), (59.96, 0.1, "01:00.0"), (-0.04, 1, "00:00"), (86399, 1, "23:59:59"),
])
def test_elapsed_labels(seconds, step, text):
    assert format_elapsed(seconds, step) == text


@pytest.mark.parametrize("span, step", [(30, 5), (60, 10), (300, 60), (1200, 300), (7200, 900), (2, 0.5), (0.3, 0.05)])
def test_ticks_at_steps_people_count_in(span, step):
    assert tick_step(span) == step


def test_a_very_long_span_still_gets_a_few_ticks():
    assert 10 * 86400 / tick_step(10 * 86400) <= 8


def test_the_axis_ticks_from_the_start(qapp):
    axis = ElapsedAxisItem(1000.0, orientation="bottom")
    ((step, values),) = axis.tickValues(995.0, 1031.0, 600)
    assert step == 5 and values[0] == 995.0 and values[-1] == 1030.0  # -00:05, 00:00 … 00:30
    assert axis.tickStrings(values[:3], 1, step) == ["-00:05", "00:00", "00:05"]
    assert axis.tickValues(10.0, 10.0, 600) == []
    ((fine, _),) = axis.tickValues(1000.0, 1001.0, 600)
    assert fine == 0.2 and axis.tickStrings([1000.2], 1, fine) == ["00:00.2"]
    ((narrow, _),) = axis.tickValues(1000.0, 1030.0, 150)  # little room: fewer labels
    assert narrow == 15
