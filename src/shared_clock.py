"""The shared reference clock of all recorded timestamps.

Sample timestamps, markers and session events are all seconds on
``pylsl.local_clock()`` (see docs/signal_synchronization.md §3), so they line
up in the CSV files. Without liblsl, ``time.time()`` stands in.
"""

import time

try:
    import pylsl as _pylsl
except Exception:  # pragma: no cover - liblsl missing
    _pylsl = None

NAME = "pylsl.local_clock" if _pylsl is not None else "time.time"


def now() -> float:
    """Current time on the shared clock, in seconds."""
    return _pylsl.local_clock() if _pylsl is not None else time.time()
