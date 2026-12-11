"""The whole session under the plots: one signal's envelope, its gaps, and the window on it."""
import numpy as np
import pytest

from src.ui_common.plots import GAP_COLOR
from src.viewer.overview import OverviewBar, envelope


def test_the_envelope_is_each_slices_lowest_and_highest_value():
    times = np.arange(0.0, 100.0, 0.01)
    values = np.sin(times) * times
    values[500] = np.nan  # a missing value is skipped
    middles, lows, highs = envelope(times, values, 0.0, 100.0, buckets=50)
    assert len(middles) == 50 and middles[0] == pytest.approx(1.0)
    for index in (0, 7, 49):
        inside = (times >= index * 2) & (times < (index + 1) * 2) & np.isfinite(values)
        assert lows[index] == pytest.approx(values[inside].min())
        assert highs[index] == pytest.approx(values[inside].max())


def test_slices_without_samples_are_empty():
    times = np.concatenate([np.arange(0.0, 10.0, 0.1), np.arange(20.0, 30.0, 0.1)])
    middles, lows, highs = envelope(times, np.ones_like(times), 0.0, 30.0, buckets=30)
    assert np.isnan(lows[12:18]).all() and np.isfinite(lows[:9]).all() and np.isfinite(highs[21:]).all()
    _, lows, _ = envelope(np.empty(0), np.empty(0), 0.0, 1.0, buckets=4)
    assert np.isnan(lows).all()


@pytest.fixture
def bar(qtbot):
    widget = OverviewBar()
    qtbot.addWidget(widget)
    widget.resize(900, 84)
    widget.show()
    widget.set_session(100.0, (95.0, 400.0))
    widget.moves = []
    widget.window_changed.connect(lambda left, right: widget.moves.append((left, right)))
    return widget


def test_it_draws_one_signal_and_its_gaps(bar):
    times = np.arange(95.0, 400.0, 0.5)
    bar.set_signal("C23:DATA:S1-D1 760", times, np.cos(times), (0, 1), gaps=[(200.0, 210.0)])
    assert bar.label.toPlainText() == "S1-D1 760   C23 · DATA" and bar.signal_key == "C23:DATA:S1-D1 760"
    x, y = bar.curve.getData()
    assert len(x) > 100 and y.min() >= -1 and y.max() <= 1
    assert bar.shade.spans() == [(200.0, 210.0, GAP_COLOR)]
    bar.set_signal("C23:DATA:S1-D2 760", None, None)  # not read yet: only its name
    assert bar.curve.getData()[0] is None or len(bar.curve.getData()[0]) == 0
    assert bar.label.toPlainText() == "S1-D2 760   C23 · DATA" and bar.shade.spans() == []


def test_the_window_is_a_region_on_it(bar):
    bar.set_window(110.0, 140.0)
    assert bar.window() == pytest.approx((110.0, 140.0)) and bar.moves == []  # set by the program
    bar.region.setRegion((150.0, 180.0))  # dragged
    assert bar.moves[-1] == pytest.approx((150.0, 180.0))


def test_a_click_centres_the_window_inside_the_session(bar):
    bar.set_window(110.0, 140.0)
    bar.centre_on(300.0)
    assert bar.moves[-1] == pytest.approx((285.0, 315.0))
    bar.centre_on(399.0)  # near the end: the window stays inside
    assert bar.moves[-1] == pytest.approx((370.0, 400.0))
    bar.centre_on(0.0)
    assert bar.moves[-1] == pytest.approx((95.0, 125.0))
