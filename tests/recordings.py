"""Small recordings written by hand in the recorder's format (CSV + session manifest v1), for the
viewer's tests: no recorder, no threads. ``tests/test_recording_io.py`` checks the format against
what the recorder really writes."""
from __future__ import annotations

import csv
import json
from pathlib import Path

import numpy as np

PREFIX = "recording_20261028_112724"
START = 1000.0  # the session's start on the shared clock
UNIX_OFFSET = 1_793_186_844.0 - START


def write_session(folder: Path, prefix: str = PREFIX, preset: str = "Lab", seconds: float = 60.0,
                  streams: dict | None = None, events: list | None = None, manifest: bool = True) -> Path:
    """A session in ``folder``; returns its manifest's path (or a CSV's without a manifest).

    ``streams``: ``{(device, stream): (rate_hz, [channels])}``; each channel is a sine of its own
    frequency from START to START + seconds. ``events``: ``[(time from start, type, number, name)]``.
    """
    folder.mkdir(parents=True, exist_ok=True)
    streams = streams if streams is not None else {
        ("C23", "DATA"): (10.0, ["S1-D1 760", "S1-D1 850"]),
        ("Berry", "PPG"): (50.0, ["pleth"]),
    }
    events = events if events is not None else [
        (5.0, "marker", 1, "start"), (12.5, "note", 0, "moved"), (20.0, "pause", 0, ""),
        (25.0, "resume", 0, ""), (40.0, "device_marker", 7, "7"),
    ]
    devices: dict[str, list] = {}
    for (device, stream), (rate, channels) in streams.items():
        times = START + np.arange(0.0, seconds, 1.0 / rate)
        path = folder / f"{prefix}_{device}_{stream}.csv"
        with open(path, "w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["timestamp", *channels])
            for t in times:
                writer.writerow([repr(float(t))] + [f"{np.sin((i + 1) * (t - START)):.5f}" for i in range(len(channels))])
        devices.setdefault(device, []).append({
            "name": stream, "kind": "signals", "file": path.name, "sampling_rate_hz": rate,
            "channels": [{"name": name, "details": {"unit": "V"}} for name in channels],
            "rows_written": len(times), "first_timestamp": float(times[0]), "last_timestamp": float(times[-1]),
        })
    markers = folder / f"{prefix}_markers.csv"
    with open(markers, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "type", "number", "name"])
        for at, kind, number, name in events:
            writer.writerow([repr(START + at), kind, number, name])
    if not manifest:
        return next(folder.glob(f"{prefix}_*_*.csv"))
    content = {
        "format": "signal_recorder.session", "format_version": 1,
        "session": {"preset": preset},
        "started_at": "2026-10-28T11:27:24.000+00:00", "stopped_at": "2026-10-28T11:28:24.000+00:00",
        "duration_s": seconds, "paused_s": 0.0,
        "clock": {"name": "pylsl.local_clock",
                  "at_start": {"shared": START, "unix": START + UNIX_OFFSET},
                  "at_stop": {"shared": START + seconds, "unix": START + seconds + UNIX_OFFSET}},
        "markers_file": markers.name,
        "devices": [{"name": name, "plugin": {"directory": "x", "class": name}, "settings": {}, "info": {},
                     "streams": entries} for name, entries in devices.items()],
    }
    path = folder / f"{prefix}_session.json"
    path.write_text(json.dumps(content), encoding="utf-8")
    return path
