"""TimebaseReconstructor: frame counter -> acquisition time (docs/signal_synchronization.md)."""

import numpy as np
import pytest

from src.plugins.devices.timebase import TimebaseReconstructor

FS = 10.0
T0 = 1000.0  # acquisition time of frame 0


def acquisition(frame, fs=FS):
    return T0 + frame / fs


def test_prompt_delivery_is_reproduced_exactly():
    tb = TimebaseReconstructor(FS)
    out = [tb.timestamp(frame, acquisition(frame)) for frame in range(200)]
    assert out == pytest.approx([acquisition(f) for f in range(200)], abs=1e-9)


def test_bursty_delivery_gets_exact_spacing_and_true_times():
    """A sender stamps at push time and delivers 10 frames at once (Cortivision LSL)."""
    tb = TimebaseReconstructor(FS)
    out = []
    for frame in range(400):
        burst_end = (frame // 10) * 10 + 9
        raw = acquisition(burst_end) + 0.002  # stamped when the burst is pushed
        out.append(tb.timestamp(frame, raw))
    out = np.array(out)
    steady = out[50:]  # after the first bursts snapped the anchor down
    assert np.diff(steady) == pytest.approx(np.full(len(steady) - 1, 1 / FS), abs=1e-9)
    # Within a few ms of the true acquisition time, despite up to 0.9 s of burst delay.
    assert np.max(np.abs(steady - acquisition(np.arange(50, 400)))) < 0.01


def test_gap_in_frames_is_kept_as_a_gap():
    tb = TimebaseReconstructor(FS)
    before = [tb.timestamp(f, acquisition(f)) for f in range(100)]
    after = tb.timestamp(150, acquisition(150) + 3.0)  # delivered late after an outage
    assert after - before[-1] == pytest.approx(51 / FS, abs=1e-6)


def test_counter_reset_reanchors():
    tb = TimebaseReconstructor(FS)
    for frame in range(100):
        tb.timestamp(frame, acquisition(frame))
    restart = acquisition(99) + 5.0  # the source restarts 5 s later with frame 0
    out = [tb.timestamp(frame, restart + frame / FS) for frame in range(20)]
    assert out == pytest.approx([restart + f / FS for f in range(20)], abs=1e-6)


def test_timestamps_never_go_backwards():
    tb = TimebaseReconstructor(FS)
    rng = np.random.default_rng(0)
    out = []
    for frame in range(500):
        out.append(tb.timestamp(frame, acquisition(frame) + float(rng.uniform(0, 0.5))))
    assert np.all(np.diff(out) >= 0)


def _final_error(true_fs, estimate_rate):
    """Max error over the last 10 s of two minutes of prompt delivery at ``true_fs``."""
    tb = TimebaseReconstructor(FS, estimate_rate=estimate_rate)
    frames = np.arange(int(120 * true_fs))
    out = np.array([tb.timestamp(f, acquisition(f, true_fs) + 0.001) for f in frames])
    return float(np.max(np.abs(out[-100:] - acquisition(frames[-100:], true_fs)))), tb


def test_rate_estimation_removes_lag_of_a_slower_device():
    """The device really runs 1% slower than declared (unreliable declared rate)."""
    true_fs = FS * 0.99
    error, tb = _final_error(true_fs, estimate_rate=True)
    assert error < 0.01
    assert tb.fs == pytest.approx(true_fs, rel=1e-3)
    lag, _ = _final_error(true_fs, estimate_rate=False)
    assert lag > 0.1  # without the estimate the creep correction stays behind


def test_faster_device_is_tracked_by_the_anchor():
    """1% faster than declared: every sample lowers the anchor, so times follow the device.

    The rate itself is not refined in this direction (todo L15).
    """
    error, _ = _final_error(FS * 1.01, estimate_rate=True)
    assert error < 0.005


def test_batch_times_match_single_frames():
    tb = TimebaseReconstructor(100.0)
    tb.update(99, T0 + 99 / 100.0)
    batch = tb.times(0, 100)
    tb_single = TimebaseReconstructor(100.0)
    tb_single.update(99, T0 + 99 / 100.0)
    singles = [tb_single.time_for(f) for f in range(100)]
    assert batch == pytest.approx(singles, abs=1e-12)
    assert np.diff(batch) == pytest.approx(np.full(99, 0.01), abs=1e-12)
