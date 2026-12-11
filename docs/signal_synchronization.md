# Signal synchronization

How samples from any device are placed on a single timeline so the live preview
can overlay streams and the per-stream CSV files can be cross-analyzed after a
session.

This document describes the **general strategy** and the rules a device plugin
must follow to be "well synchronized". The current plugins (Muse S Athena,
Spectrum C23, DT9800) and the `TimebaseReconstructor` helper appear only as
worked examples of applying that strategy.

![Signal synchronization](signal_synchronization.svg)

## 1. The problem

Devices recorded together don't share a clock or a delivery model. Their native
timestamps are unreliable for cross-device comparison, each for a different
reason — a sender may stamp at *push* time and deliver in bursts, a device may
expose no per-sample timestamp at all (only the time a buffer was drained), or a
free-running device clock may drift against the PC. If each stream is plotted or
saved on its own notion of time, the same real instant lands at different
numbers on different streams, and lost-data gaps get smeared away.

The goal is that **every recorded sample carries its true acquisition time on one
shared clock**, so samples taken at the same instant get (nearly) the same
number. Then GUI overlay and CSV alignment are trivial and real gaps stay
visible.

## 2. The contract (the one rule)

> Every sample pushed onto a stream's `data_queue` is
> `{'timestamp': t, 'data': [...]}` where **`t` is the sample's acquisition time
> expressed in seconds on the shared reference clock** (§3).

Fast devices queue many samples at once with `stream.put_samples(timestamps,
values)` — a `SampleBlock` of n samples — and then every entry of `timestamps`
follows the same rule. So do marker streams (`DeviceStream.MARKERS`): `t` is
when the marker happened, e.g. an LSL marker outlet stamps each marker with
`local_clock()` when it receives it.

The recording controller writes `t` verbatim to CSV; the GUI rebases `t` onto
wall clock for display (§5). Both consumers are device-agnostic — they simply
trust the contract. **A device is "well synchronized" exactly when it honors
it.** Everything else in this document is about *how* a plugin can produce such a
`t` for its particular hardware.

## 3. The shared reference clock

Choose one clock that is **shared by every process on the machine**, monotonic,
and high-resolution. This project uses **`pylsl.local_clock()`** (the clock LSL
uses internally), so the chosen domain throughout is the `local_clock()` domain.

A device only needs *some* way to land its samples in that domain. The existing
plugins illustrate the common routes:

- An LSL inlet opened with `processing_flags=pylsl.proc_clocksync` folds a remote
  sender's timestamps into the local `local_clock()` domain automatically.
- A library may already emit acquisition stamps in that domain (OpenMuse does).
- A driver-polled device can simply read `pylsl.local_clock()` itself at a known
  moment (the DT9800 reads it when it drains a buffer).

Because everything lands in one domain, cross-device alignment is a subtraction —
no NTP, no per-pair clock fitting.

## 4. Getting a device onto the timeline

There are three general situations. Pick the lightest one that applies to your
device.

### 4a. The source already gives clean acquisition stamps

If the device/library hands you acquisition-time stamps already in the shared
domain, with low jitter and no push-time batching, **pass them through
unchanged**.

*Example:* Muse via OpenMuse (`muse_s_athena.py`) puts each inlet timestamp
straight onto the queue.

### 4b. Native stamps are unreliable, but a monotonic sample counter exists

If the device exposes a hardware counter that increments by one per acquired
sample (and keeps counting through delivery outages), reconstruct acquisition
time from it:

```
t = anchor + index / rate
```

- **`index / rate`** restores exact `1/rate` spacing, removing all delivery
  jitter, and a jump in `index` reproduces a *real* gap of `Δindex / rate`
  instead of smearing it — so lost data and interruptions stay visible.
- **`anchor`** (the acquisition time of `index = 0`) is the only unknown. Track
  it as the **lower envelope** of the observed `raw_stamp - index/rate`: a raw
  stamp is acquisition time *plus* a delivery delay that is always `>= 0` and
  `~0` for the freshest sample, so the windowed minimum approaches the true
  anchor from above. Snap the anchor down immediately when a prompt sample lowers
  it (always safe); creep it up only slowly to track device-vs-PC drift. Steering
  symmetrically toward the raw stamp would bias the anchor late, because stale
  post-outage samples carry large delays.
- A counter that goes **backwards** means the source restarted → re-anchor from
  that sample (the real gap is preserved).
- If the declared `rate` is unreliable, **refine it online** from the slope
  between prompt (lower-envelope) samples; otherwise a small rate error
  accumulates into a steady lag.

This codebase provides a reusable implementation of exactly this technique —
**`TimebaseReconstructor`** (`src/plugins/devices/timebase.py`):

- `timestamp(frame, raw_ts)` — per-sample convenience (`update` + `time_for`).
- `update(frame, raw_ts)` / `time_for(frame)` — advance the anchor from one
  observation / read one frame's time.
- `times(start_frame, count)` — a buffer of consecutive frames at once.
- `estimate_rate=True` enables the online rate refinement.

*Examples:* the Spectrum C23 LSL reader (`spectrum_c23/lsl_reader.py`) uses it
per sample with `estimate_rate=True` (push-time/bursty delivery, declared rate
unreliable); the DT9800 (`dt9800.py`) uses the batch form with
`estimate_rate=False` (rate already measured from the coerced hardware clock); the
Berry BM1000C (`berry_bm1000c.py`) uses it per packet with `estimate_rate=True`:
Bluetooth delivers packets in bursts, and its counter is an 8-bit packet index that
`FrameCounter` unwraps (by the time since the last packet when more than 255 are
missing), so lost packets leave real gaps. Packets of the very first burst share its
arrival time until the anchor has settled.

### 4c. Only wall clock is available

If there is neither a shared-domain stamp nor a counter, `time.time()` is
tolerated — the GUI recognizes the wall-clock domain (offset `0.0`) — but you
lose sub-millisecond cross-device alignment, so prefer 4a/4b when possible.

## 5. Consumers (device-agnostic)

**CSV** — `src/backend/recording_controller.py` writes one file per
`(device, stream)` with the contract timestamp verbatim in the first column. No
domain conversion happens on disk, so two CSVs from one session align by direct
subtraction and match what the GUI showed. Markers and automatic session events
(markers CSV) are stamped on the same clock (`src/shared_clock.py`). The session
manifest (`recording_<ts>_session.json`) stores the shared clock and the wall
clock read together at start and stop, so a timestamp converts to Unix time as
`t - clock.at_start.shared + clock.at_start.unix`.

**GUI** — `src/gui/widgets/signal_plot_panel.py` converts each stream's
timestamps to wall clock for the time axis using a **pure clock-domain offset**:
either `0.0` (already wall-clock) or `now - pylsl.local_clock()` (local_clock
domain), whichever places the newest sample closest to "now". The offset is a
clock-*domain* difference only — never derived from when a batch happened to
arrive, which would bake each stream's startup backlog and latency into a
permanent relative shift. Because every device honors the contract, they all
select the same offset and line up.

## 6. Invariants & pitfalls

- **One acquisition timestamp per sample, in the shared domain.** This is the
  whole contract (§2).
- **Preserve gaps.** Never interpolate across lost data. In particular, **don't
  use liblsl `proc_dejitter`** on a bursty/interruptible inlet: it regresses
  timestamps against the nominal rate and extrapolates across real gaps, gluing
  post-interruption data to the prior segment and accumulating latency versus
  other devices. Use `proc_clocksync` plus counter reconstruction (§4b).
- **Flush stale buffering at `start()`.** Samples buffered before reading begins
  would otherwise replay as a startup shift (`LslReader._flush_backlog`).
- **Re-anchor cleanly on (re)start** so a stop/start cycle, or a source restart,
  doesn't inherit a stale anchor.
- **Don't derive GUI/CSV offsets from arrival time** (§5).
- Count every sample: `stream.increment_sample_count()` per sample dict
  (`put_samples` counts its block) — the health monitor watches that counter.

## 7. Checklist: a well-synchronized new device

When adding a plugin (see `CLAUDE.md` → *Adding a device plugin*):

1. **Emit acquisition time in the shared (`pylsl.local_clock()`) domain.**
2. **Clean native stamps in that domain?** Pass them through (§4a).
3. **Jittery/push-time stamps but a monotonic per-sample counter?** Reconstruct
   with `t = anchor + index/rate` (§4b) — `TimebaseReconstructor` implements it.
   Use `estimate_rate=True` when the declared rate is unreliable, `False` when
   it's measured from hardware; `timestamp()` for per-sample delivery,
   `update()` + `times()` for buffered/batch delivery.
4. **Only wall clock?** Tolerated, but prefer 2/3 (§4c).
5. **At `start()`:** flush any backlog and (re)create the reconstructor.
6. **Preserve gaps** and **re-anchor on a counter reset** — the reconstructor
   does both for you.

## See also

- Diagram source: [`signal_synchronization.puml`](signal_synchronization.puml)
  (rendered to `signal_synchronization.svg`).
- `CLAUDE.md` — architecture and the device-plugin contract.
- `docs/gui_architecture.md` — GUI internals, including the preview path.
- Verified device-timing notes live in the project memory
  (`cortivision-lsl-timing-facts`, `dt9800-hardware-facts`).
