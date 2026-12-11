"""Worker-process device host.

Runs one real :class:`BaseDevice` plugin in an isolated child process so a
native crash in a driver DLL (e.g. the Open Layers / DT9800 fault) kills only
this worker, never the GUI. The plugin is unaware it runs here; it is rebuilt
from a picklable :class:`DeviceSpec` and driven through the ordinary
``BaseDevice`` lifecycle in response to RPCs from the parent's
:class:`DeviceProxy`.
"""

import asyncio
import logging
import queue as queue_mod
import threading
import time

from src.backend import device_ipc as ipc
from src.backend.plugins_manager import PluginsManager
from src.backend.session_manifest import plain
from src.logging_setup import configure_worker_logging
from src.plugins.devices.base_device import SampleBlock

logger = logging.getLogger(__name__)


def run_device_host(spec, conn, data_queue, log_queue, log_level) -> None:
    """Worker-process entry point (must be importable for Windows ``spawn``).

    Args:
        spec: :class:`DeviceSpec` describing the plugin to build.
        conn: Parent end's peer of the control ``Pipe``.
        data_queue: ``multiprocessing.Queue`` for ``(stream_name, SampleBlock)`` messages.
        log_queue: ``multiprocessing.Queue`` carrying log records to the parent.
        log_level: Effective root log level inherited from the parent.
    """
    configure_worker_logging(log_queue, log_level, label=spec.device_name)
    host = DeviceHost(spec, conn, data_queue)
    try:
        asyncio.run(host.serve())
    except Exception:
        logger.exception("[%s] device host crashed", spec.device_name)


class DeviceHost:
    """Serves device RPCs and pumps acquired samples back to the parent."""

    def __init__(self, spec, conn, data_queue):
        self.spec = spec
        self.conn = conn
        self.data_queue = data_queue
        self.device = None

        self._pump_thread = None
        self._pump_running = False
        # Streams whose samples could not be joined into blocks (warned once).
        self._unjoinable: set[str] = set()
        # The battery report last sent to the parent (only changes are sent).
        self._battery_sent: dict | None = None

    # ------------------------------------------------------------------
    #  RPC serving
    # ------------------------------------------------------------------

    async def serve(self) -> None:
        """Read and dispatch control RPCs until shutdown or a broken pipe."""
        loop = asyncio.get_running_loop()
        while True:
            try:
                request = await loop.run_in_executor(None, self.conn.recv)
            except (EOFError, OSError):
                break

            request_id, verb, args = request
            if verb == ipc.SHUTDOWN:
                await self._handle_shutdown()
                self._reply(request_id, True, None)
                break
            try:
                payload = await self._dispatch(verb, args)
                if isinstance(payload, dict) and self.device is not None:
                    # Messages for the user travel with the reply (after a failed
                    # call they wait for the next one).
                    payload["notices"] = self.device.take_user_notices()
                self._reply(request_id, True, payload)
            except Exception as exc:
                logger.exception("[%s] RPC %s failed", self.spec.device_name, verb)
                self._reply(request_id, False, repr(exc))

        self._stop_pump()

    def _reply(self, request_id: int, ok: bool, payload) -> None:
        try:
            self.conn.send((request_id, ok, payload))
        except (BrokenPipeError, OSError):
            pass

    async def _dispatch(self, verb, args):
        if verb == ipc.CONNECT:
            if self.device is None:
                self._build_device()
            ok = bool(await self.device.connect())
            return {
                "ok": ok,
                "requires_calibration": bool(self.device.requires_calibration),
                "streams": self._stream_metadata() if ok else [],
                "device_info": self._device_info() if ok else {},
            }

        if self.device is None:
            # The plugin was never built (its connect failed): there is
            # nothing to stop or release, e.g. when a failed connect is undone.
            if verb in (ipc.STOP_READING, ipc.DISCONNECT):
                return {"ok": True}
            raise RuntimeError(f"{verb}: the device was never connected")

        if verb == ipc.CALIBRATE:
            ok = bool(await self.device.calibrate())
            return {"ok": ok, "report": self.device.get_calibration_report()}

        if verb == ipc.START_READING:
            ok = bool(await self.device.start_data_reading())
            if ok:
                self._start_pump()
            # Rates/channels may only be known after the hardware starts.
            return {"ok": ok, "streams": self._stream_metadata(), "device_info": self._device_info()}

        if verb == ipc.STOP_READING:
            self._stop_pump()
            return {"ok": bool(await self.device.stop_data_reading())}

        if verb == ipc.DISCONNECT:
            self._stop_pump()
            return {"ok": bool(await self.device.disconnect())}

        if verb == ipc.RESTORE:
            ok = bool(await self.device.restore_connection())
            if ok:
                self._start_pump()
            return {"ok": ok, "streams": self._stream_metadata(), "device_info": self._device_info()}

        if verb == ipc.TEST_CONNECTION:
            return {"ok": bool(self.device.test_connection())}

        raise ValueError(f"Unknown RPC verb: {verb!r}")

    async def _handle_shutdown(self) -> None:
        self._stop_pump()
        if self.device is not None:
            try:
                await self.device.disconnect()
            except Exception:
                logger.exception("[%s] shutdown disconnect failed", self.spec.device_name)

    # ------------------------------------------------------------------
    #  Device construction / metadata
    # ------------------------------------------------------------------

    def _build_device(self) -> None:
        device = PluginsManager().load_device_plugin(
            self.spec.directory_name,
            self.spec.class_name,
            device_name=self.spec.device_name,
            init_kwargs=self.spec.init_kwargs,
            streams=self.spec.enabled_streams or None,
        )
        if device is None:
            raise RuntimeError(
                f"Could not build {self.spec.class_name} from "
                f"'{self.spec.directory_name}'"
            )
        self.device = device

    def _stream_metadata(self) -> list[dict]:
        meta = []
        for stream in self.device.get_streams().values():
            names, details = stream.get_signals_info()
            meta.append({
                "name": stream.name,
                "kind": stream.kind,
                "channels": list(names),
                # Plain values (dataclasses as dicts), so the manifest keeps their fields.
                "details": [plain(d) for d in details],
                "sampling_rate": stream.get_sampling_rate(),
            })
        return meta

    def _device_info(self) -> dict:
        try:
            return plain(self.device.get_device_info())
        except Exception:
            logger.exception("[%s] get_device_info failed", self.spec.device_name)
            return {}

    # ------------------------------------------------------------------
    #  Sample pump (drains plugin stream queues -> parent data queue)
    # ------------------------------------------------------------------

    def _start_pump(self) -> None:
        if self._pump_running and self._pump_thread is not None and self._pump_thread.is_alive():
            return
        self._pump_running = True
        self._pump_thread = threading.Thread(
            target=self._pump_loop, daemon=True, name="HostPump"
        )
        self._pump_thread.start()

    def _stop_pump(self) -> None:
        self._pump_running = False
        thread = self._pump_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        self._pump_thread = None

    def _pump_loop(self) -> None:
        try:
            self._pump_samples()
        finally:
            if self._pump_thread is threading.current_thread():
                self._pump_running = False

    def _pump_samples(self) -> None:
        streams = list(self.device.get_streams().values())
        pending: dict[str, list] = {s.name: [] for s in streams}
        last_flush = time.monotonic()

        while self._pump_running:
            moved = False
            for stream in streams:
                data_queue = stream.get_data_queue()
                items = pending[stream.name]
                while len(items) < ipc.PUMP_MAX_ITEMS:
                    try:
                        items.append(data_queue.get_nowait())
                        moved = True
                    except queue_mod.Empty:
                        break

            now = time.monotonic()
            due = now - last_flush >= ipc.PUMP_FLUSH_INTERVAL_S
            full = any(len(items) >= ipc.PUMP_MAX_ITEMS for items in pending.values())
            if due or full:
                self._flush(pending)
                self._send_status()
                last_flush = now

            if not moved:
                time.sleep(ipc.PUMP_POLL_S)

        self._flush(pending)

    def _send_status(self) -> None:
        """Send the device's battery report to the parent when it changed."""
        battery = self.device.get_battery()
        if battery == self._battery_sent:
            return
        self._battery_sent = battery
        try:
            self.data_queue.put((ipc.DEVICE_STATUS, {"battery": battery}))
        except Exception:
            pass  # parent gone / queue closed

    def _flush(self, pending: dict[str, list]) -> None:
        """Send each stream's pending samples to the parent as one block."""
        for name, items in pending.items():
            if not items:
                continue
            try:
                payload = SampleBlock.from_items(items)
            except (TypeError, ValueError, KeyError) as exc:
                # Not one numeric table (e.g. samples with different numbers of
                # values): send the items one by one, as the plugin queued them.
                if name not in self._unjoinable:
                    self._unjoinable.add(name)
                    logger.warning(
                        "[%s] samples of stream %s can't be joined into blocks (%s); "
                        "sending them one by one", self.spec.device_name, name, exc,
                    )
                payload = items
            try:
                self.data_queue.put((name, payload))
            except Exception:
                # Parent gone / queue closed: nothing useful to do here.
                pass
            pending[name] = []
