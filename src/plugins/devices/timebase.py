"""Shared timestamp reconstruction for hardware frame counters.

Several devices in this project deliver samples whose native timestamps are
unreliable for cross-device synchronization: a sender may stamp at *push* time
in bursts (Cortivision Spectrum over LSL), or timestamps may only be available
as the wall-clock time a polled buffer was drained (DT9800 USB ADC). In both
cases the hardware exposes a **monotonic frame counter** that increments by one
per acquired sample and keeps ticking through delivery outages.

``TimebaseReconstructor`` maps that frame counter to acquisition times in the
``pylsl.local_clock()`` domain shared by every device, so the GUI and CSV stay
aligned. See ``docs/signal_synchronization.md`` for the full architecture.
"""

import logging

import numpy as np

logger = logging.getLogger(__name__)


class TimebaseReconstructor:
    """Map a monotonic hardware frame counter to local_clock acquisition times.

    Reconstructed time is ``t = anchor + frame / fs``, which restores exact
    ``1/fs`` spacing. ``anchor`` tracks the **lower envelope** of
    ``raw_ts - frame/fs``: a sample's raw timestamp is its acquisition time plus
    a delivery delay that is always ``>= 0`` (``~0`` for the freshest sample of a
    burst / the most recently polled frame), so the minimum of ``raw - frame/fs``
    over a window approaches the true acquisition anchor from above. Snapping the
    anchor down is always safe; upward correction is a slow windowed creep so
    post-outage stale bursts cannot drag the anchor late.

    Because the frame counter keeps advancing during a delivery outage, a frame
    jump automatically reproduces the real gap instead of gluing the post-outage
    data to the prior segment. A frame counter going **backwards** means the
    source restarted; the reconstructor re-anchors cleanly from that sample.

    Supports two delivery models:

    - **per-sample** (e.g. Spectrum LSL): call :meth:`timestamp` per sample.
    - **per-buffer/batch** (e.g. DT9800): call :meth:`update` once with the
      buffer's last frame and the drain time, then :meth:`times` to get the
      timestamp for every frame in the buffer.

    Args:
        fs: Nominal sampling rate in Hz.
        estimate_rate: When True, refine ``fs`` online from prompt envelope
            samples (use when the declared rate is unreliable, e.g. Spectrum).
            Leave False when the rate is already measured from hardware (DT9800).
        window_s: Envelope / drift-correction window length in seconds.
        gain: Fraction of ``(window_min - anchor)`` applied per window.
    """

    RATE_BASELINE_MIN_S = 15.0   # min envelope baseline before estimating the true rate
    RATE_MAX_DEVIATION = 0.05    # reject rate estimates >5% off the declared rate

    def __init__(self, fs, *, estimate_rate=False, window_s=5.0, gain=0.3):
        self._fs_nominal = float(fs)
        self._fs = float(fs)
        self._estimate_rate = bool(estimate_rate)
        self._window_s = float(window_s)
        self._gain = float(gain)

        self._anchor = None
        self._prev_frame = None
        self._last_ts = None
        self._window_start = None
        self._window_min = None
        self._window_min_frame = None
        self._window_min_raw = None
        self._rate_ref = None

    @property
    def fs(self) -> float:
        """Current (possibly rate-refined) sampling rate in Hz."""
        return self._fs

    def update(self, frame: float, raw_ts: float) -> None:
        """Advance the anchor/rate/window from one envelope observation.

        ``frame`` is the hardware frame number of a promptly-delivered sample and
        ``raw_ts`` its raw local_clock timestamp. For batch delivery, pass the
        buffer's last frame and the time the buffer was drained.
        """
        cand = raw_ts - frame / self._fs
        reset = self._prev_frame is not None and frame < self._prev_frame
        if self._anchor is None or reset or cand < self._anchor:
            if reset:
                logger.info(
                    f"Frame counter reset ({self._prev_frame:.0f} -> {frame:.0f}), "
                    "re-anchoring timestamps"
                )
                self._rate_ref = None
            self._anchor = cand
            self._start_window(frame, raw_ts, cand)
        else:
            if cand < self._window_min:
                self._window_min = cand
                self._window_min_frame = frame
                self._window_min_raw = raw_ts
            if raw_ts - self._window_start >= self._window_s:
                self._anchor += self._gain * (self._window_min - self._anchor)
                if self._estimate_rate:
                    self._update_rate(frame)
                self._start_window(frame, raw_ts, raw_ts - frame / self._fs)
        self._prev_frame = frame

    def time_for(self, frame: float) -> float:
        """Reconstructed time for a single frame, clamped monotonic."""
        ts = self._anchor + frame / self._fs
        # Snap-downs within the first burst can step the anchor back before it
        # has converged; clamp so emitted timestamps never run backwards.
        if self._last_ts is not None and ts < self._last_ts:
            ts = self._last_ts
        self._last_ts = ts
        return ts

    def times(self, start_frame: float, count: int) -> np.ndarray:
        """Reconstructed times for ``count`` consecutive frames from a buffer.

        Returns a float array; values are clamped so the run never steps below
        the previously emitted timestamp.
        """
        ts = self._anchor + (start_frame + np.arange(count)) / self._fs
        if self._last_ts is not None:
            np.maximum(ts, self._last_ts, out=ts)
        if count:
            self._last_ts = float(ts[-1])
        return ts

    def timestamp(self, frame: float, raw_ts: float) -> float:
        """Per-sample convenience: :meth:`update` then :meth:`time_for`."""
        self.update(frame, raw_ts)
        return self.time_for(frame)

    def _start_window(self, frame: float, raw_ts: float, cand: float) -> None:
        self._window_start = raw_ts
        self._window_min = cand
        self._window_min_frame = frame
        self._window_min_raw = raw_ts

    def _update_rate(self, current_frame: float) -> None:
        """Estimate the true device rate from prompt envelope samples.

        Each window-min sample has near-zero delivery delay, so its
        ``(frame, raw_ts)`` pair lies on the true acquisition clock; the slope
        between two such pairs over a long baseline measures the actual rate.
        With the declared rate alone, any rate error accumulates into a steady
        lag the creep correction can never fully remove.
        """
        if self._rate_ref is None:
            self._rate_ref = (self._window_min_frame, self._window_min_raw)
            return
        ref_frame, ref_raw = self._rate_ref
        baseline = self._window_min_raw - ref_raw
        if baseline < self.RATE_BASELINE_MIN_S or self._window_min_frame <= ref_frame:
            return
        fs_est = (self._window_min_frame - ref_frame) / baseline
        if abs(fs_est - self._fs_nominal) > self.RATE_MAX_DEVIATION * self._fs_nominal:
            return
        # Rebase the anchor so reconstructed time is continuous at the current
        # frame when the rate changes.
        self._anchor += current_frame * (1.0 / self._fs - 1.0 / fs_est)
        self._fs = fs_est
