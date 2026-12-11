"""IPC contract shared between :class:`DeviceProxy` (main process) and the
:class:`DeviceHost` worker process.

A device is fully described by a picklable :class:`DeviceSpec`; the worker
rebuilds the real plugin from it via ``PluginsManager.load_device_plugin``. The
parent drives the worker over a duplex ``Pipe`` with the RPC verbs below, while
acquired samples flow back over a separate ``Queue`` as ``(stream_name,
SampleBlock)`` messages and log records over a third ``Queue``.
"""

from dataclasses import dataclass, field
from typing import Any


@dataclass
class DeviceSpec:
    """Picklable recipe for building one device plugin inside a worker process.

    Mirrors the GUI's ``DevicePreset`` but lives in the backend layer so the
    worker never imports any GUI code.
    """

    directory_name: str
    class_name: str
    device_name: str
    init_kwargs: dict[str, Any] = field(default_factory=dict)
    enabled_streams: list[str] = field(default_factory=list)


# RPC verbs (parent -> worker over the control pipe). Each request is
# ``(request_id, verb, args)`` and each reply ``(request_id, ok: bool, payload)``;
# the id lets the parent recognise (and drop) a reply to an earlier request.
CONNECT = "connect"
CALIBRATE = "calibrate"
START_READING = "start_reading"
STOP_READING = "stop_reading"
DISCONNECT = "disconnect"
RESTORE = "restore"
TEST_CONNECTION = "test_connection"
SHUTDOWN = "shutdown"

# In-child sample pump (worker -> parent over the data queue). Each message is
# ``(stream_name, SampleBlock)``: whatever was queued on the stream since the
# last flush, joined into one block (one pickle instead of one per sample). If
# a plugin's samples don't form a numeric table, the items go as a list instead.
#
# A change of the device's status goes the same way, as ``(DEVICE_STATUS,
# {"battery": {...} | None})`` (no stream is named None).
DEVICE_STATUS = None
PUMP_FLUSH_INTERVAL_S = 0.05   # flush pending samples at least this often
PUMP_MAX_ITEMS = 1000          # per-stream queue items that force an immediate flush
PUMP_POLL_S = 0.005            # idle sleep when no stream had pending samples
