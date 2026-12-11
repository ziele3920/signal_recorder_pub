"""Main-process stand-in for a device that actually runs in a worker process.

:class:`DeviceProxy` is a full :class:`BaseDevice` so the rest of the backend
(``DevicesController``, ``RecordingController``, ``DeviceHealthMonitor``) treats
it like any other device. It owns **local mirror streams** that the consumers
read from; a pump thread copies samples arriving from the worker over a
``multiprocessing.Queue`` into those local stream queues and bumps their sample
counters, so health and recording behave exactly as with an in-process device.

The worker is spawned/terminated/recycled here; lifecycle calls are forwarded as
RPCs over a duplex ``Pipe``. Because the real plugin and its driver DLLs live in
the worker, a native crash takes down only the worker — the proxy detects it and
the reconnection mechanism (in ``DevicesController``) recycles the process.
"""

import asyncio
import itertools
import logging
import queue as queue_mod
import threading
import time

from src.backend import device_ipc as ipc
from src.backend import device_settings
from src.backend.device_host import run_device_host
from src.backend.plugins_manager import PluginsManager
from src.backend.process_job import ProcessJob
from src.plugins.devices.base_device import BaseDevice, DeviceStream, SampleBlock

logger = logging.getLogger(__name__)


class DeviceProxy(BaseDevice):
    """A ``BaseDevice`` whose real implementation runs in a worker process."""

    # How often the pump checks for new worker helper processes to add to the job.
    ADOPT_INTERVAL_S = 2.0
    # How long disposing waits for the plugin to release its device (SHUTDOWN).
    SHUTDOWN_GRACE_S = 3.0

    def __init__(self, spec: ipc.DeviceSpec, mp_context, log_queue, log_level: int):
        super().__init__(
            spec.device_name,
            manufacturer="proxy",
            model=spec.class_name,
            streams=spec.enabled_streams or None,
        )
        self.spec = spec
        device_settings.apply(self, spec.init_kwargs)  # e.g. its health check interval
        self._ctx = mp_context
        self._log_queue = log_queue
        self._log_level = log_level
        # How long each lifecycle call may take, declared by the plugin for its
        # settings (BaseDevice.call_timeouts); a slower call means a hung worker.
        self._timeouts = PluginsManager().call_timeouts(
            spec.directory_name, spec.class_name, spec.init_kwargs
        )
        self._request_ids = itertools.count(1)

        self._proc = None
        self._job: ProcessJob | None = None  # the worker and every process it starts
        self._conn = None          # parent end of the control Pipe
        self._data_queue = None     # worker -> parent sample batches
        self._pipe_lock = threading.Lock()
        # _terminate_worker may run from the event loop and an RPC thread at once.
        self._terminate_lock = threading.RLock()

        self._pump_thread = None
        self._pump_running = False

        # Whether the session should be reading; drives replay after a recycle.
        self._want_reading = False
        # The plugin's get_device_info(), as last reported by the worker.
        self._device_info: dict = {}

    # ------------------------------------------------------------------
    #  Worker process management
    # ------------------------------------------------------------------

    def worker_alive(self) -> bool:
        return self._proc is not None and self._proc.is_alive()

    def _spawn_worker(self) -> None:
        self._terminate_worker()
        parent_conn, child_conn = self._ctx.Pipe()
        self._conn = parent_conn
        self._data_queue = self._ctx.Queue()
        self._proc = self._ctx.Process(
            target=run_device_host,
            args=(self.spec, child_conn, self._data_queue, self._log_queue, self._log_level),
            name=f"DeviceHost-{self.device_name}",
            daemon=True,
        )
        self._proc.start()
        # Before the plugin can start any helper process (the first RPC comes
        # later): whatever the worker starts then ends together with it, also
        # when the app itself dies.
        self._job = ProcessJob.attach(self._proc.pid, label=f"worker of {self.device_name}")
        # The child end is now owned by the worker; closing our copy lets the
        # pipe signal EOF correctly if the worker dies.
        child_conn.close()

    def _terminate_worker(self) -> None:
        """End the worker and everything it started; the device is then disconnected."""
        with self._terminate_lock:
            self._stop_pump()
            if self._job is not None:
                # The worker and every process it started, e.g. a streamer still
                # holding the device after a worker crash.
                self._adopt_worker_descendants()
                self._job.kill()
                self._job = None
            if self._proc is not None:
                try:
                    if self._proc.is_alive():
                        self._proc.terminate()
                    self._proc.join(timeout=3.0)
                except Exception:
                    logger.exception("[%s] error terminating worker", self.device_name)
            self._proc = None
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
            self._data_queue = None
            self._connected = False
            self._is_reading = False

    def shutdown_worker(self, grace_s: float | None = None) -> None:
        """End the worker, first letting the plugin release its device (SHUTDOWN).

        Waits up to ``grace_s`` for the plugin to disconnect; skips that if a
        call is still in flight (the pipe is busy), then ends the worker.
        """
        grace_s = self.SHUTDOWN_GRACE_S if grace_s is None else grace_s
        if self.worker_alive() and self._pipe_lock.acquire(blocking=False):
            try:
                conn = self._conn
                if conn is not None:
                    conn.send((next(self._request_ids), ipc.SHUTDOWN, None))
                    conn.poll(grace_s)
            except (OSError, ValueError):
                pass
            finally:
                self._pipe_lock.release()
        self._terminate_worker()

    # ------------------------------------------------------------------
    #  RPC client
    # ------------------------------------------------------------------

    def _timeout(self, call: str) -> float:
        """Seconds the lifecycle call ``call`` may take (see BaseDevice.call_timeouts)."""
        return float(self._timeouts.get(call) or BaseDevice.CALL_TIMEOUTS.get(call, 60.0))

    def _rpc(self, verb: str, args=None, timeout_s: float = 60.0):
        """Blocking request/reply over the control pipe (run via to_thread).

        Raises:
            TimeoutError: The worker did not answer within ``timeout_s``. It is
                then still busy with a call whose outcome is unknown, so it is
                ended (a later connect starts a fresh one).
        """
        timed_out = False
        try:
            with self._pipe_lock:
                conn = self._conn
                if conn is None:
                    raise RuntimeError(f"[{self.device_name}] worker not running")
                request_id = next(self._request_ids)
                conn.send((request_id, verb, args))
                deadline = time.monotonic() + timeout_s
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    if conn.poll(min(self.ADOPT_INTERVAL_S, remaining)):
                        reply_id, ok, payload = conn.recv()
                        if reply_id == request_id:
                            break
                        logger.warning("[%s] dropping a late reply to an earlier call", self.device_name)
                        continue
                    # A long call (e.g. helper services started, then a minute
                    # of waiting for the headset): adopt its helpers meanwhile.
                    self._adopt_worker_descendants()
        finally:
            # Lifecycle calls are when plugins start helper processes.
            self._adopt_worker_descendants()
        if timed_out:
            logger.error(
                "[%s] %s did not finish within %.0f s; ending the device worker",
                self.device_name, verb, timeout_s,
            )
            self._terminate_worker()
            raise TimeoutError(f"{verb} timed out after {timeout_s:.0f} s")
        if not ok:
            raise RuntimeError(f"RPC {verb} failed: {payload}")
        if isinstance(payload, dict):
            for message in payload.get("notices") or ():
                self._notify_user(message)  # the app takes them from the proxy
        return payload

    def _adopt_worker_descendants(self) -> None:
        """Make sure every process the worker started belongs to its job (see ProcessJob)."""
        job, proc = self._job, self._proc
        if job is not None and proc is not None:
            job.adopt_descendants(proc.pid)

    async def _rpc_async(self, verb: str, call: str, args=None):
        """Run one RPC for the lifecycle call ``call`` without blocking the event loop."""
        try:
            return await asyncio.to_thread(self._rpc, verb, args, self._timeout(call))
        except asyncio.CancelledError:
            # The caller gave up (Stop during a reconnect, Cancel during start-up)
            # while the worker is still busy: the outcome is unknown and the busy
            # worker would hold up the next call, so end it right away.
            if self.worker_alive():
                logger.warning("[%s] %s abandoned; ending the device worker", self.device_name, call)
                await asyncio.to_thread(self._terminate_worker)
            raise

    # ------------------------------------------------------------------
    #  BaseDevice lifecycle (forwarded to the worker)
    # ------------------------------------------------------------------

    async def connect(self) -> bool:
        try:
            if not self.worker_alive():
                await asyncio.to_thread(self._spawn_worker)
            payload = await self._rpc_async(ipc.CONNECT, "connect")
        except Exception:
            logger.exception("[%s] connect failed (proxy)", self.device_name)
            self._connected = False
            return False

        if not payload.get("ok"):
            self._connected = False
            return False
        self.requires_calibration = bool(payload.get("requires_calibration", False))
        self._apply_stream_metadata(payload.get("streams", []))
        self._device_info = payload.get("device_info") or {}
        self._connected = True
        return True

    async def calibrate(self) -> bool:
        try:
            payload = await self._rpc_async(ipc.CALIBRATE, "calibrate")
        except Exception:
            logger.exception("[%s] calibrate failed (proxy)", self.device_name)
            return False
        self._is_calibrated = bool(payload.get("ok"))
        self._calibration_report = payload.get("report")
        return self._is_calibrated

    async def start_data_reading(self) -> bool:
        try:
            payload = await self._rpc_async(ipc.START_READING, "start_data_reading")
        except Exception:
            logger.exception("[%s] start_data_reading failed (proxy)", self.device_name)
            return False
        if not payload.get("ok"):
            return False
        self._apply_stream_metadata(payload.get("streams", []))
        self._device_info = payload.get("device_info") or self._device_info
        self._start_pump()
        self._is_reading = True
        self._want_reading = True
        return True

    async def stop_data_reading(self) -> bool:
        self._want_reading = False
        ok = True
        try:
            if self.worker_alive():
                payload = await self._rpc_async(ipc.STOP_READING, "stop_data_reading")
                ok = bool(payload.get("ok"))
        except Exception:
            logger.exception("[%s] stop_data_reading failed (proxy)", self.device_name)
            ok = False
        await asyncio.to_thread(self._stop_pump)
        self._is_reading = False
        return ok

    async def disconnect(self) -> bool:
        self._want_reading = False
        try:
            if self.worker_alive():
                await self._rpc_async(ipc.DISCONNECT, "disconnect")
        except Exception:
            logger.exception("[%s] disconnect failed (proxy)", self.device_name)
        finally:
            # A device worker is single-use per connection: tear it down so a
            # later connect spawns a clean process with no stale driver state.
            # (In a thread: joining the worker must not freeze the GUI.)
            await asyncio.to_thread(self._terminate_worker)
            self._connected = False
            self._is_reading = False
        return True

    def test_connection(self) -> bool:
        return self.worker_alive() and self._connected

    async def restore_connection(self) -> bool:
        """In-process soft restore inside the *live* worker (cheap path).

        Used by the reconnection mechanism for recoverable stalls (LSL dropout,
        BLE hiccup) where the worker is still alive. A dead worker is handled by
        :meth:`recycle`.
        """
        if not self.worker_alive():
            return False
        try:
            payload = await self._rpc_async(ipc.RESTORE, "restore_connection")
        except Exception:
            logger.exception("[%s] restore failed (proxy)", self.device_name)
            return False
        if not payload.get("ok"):
            return False
        self._apply_stream_metadata(payload.get("streams", []))
        self._device_info = payload.get("device_info") or self._device_info
        self._start_pump()
        self._is_reading = True
        return True

    def get_device_info(self) -> dict:
        """The plugin's ``get_device_info()`` from its worker (empty before connect)."""
        return dict(self._device_info)

    async def recycle(self) -> bool:
        """Hard restore: kill the worker, spawn a fresh one, replay the session.

        This is the isolation guarantee — a brand-new process cannot inherit a
        corrupted driver state or a prior native crash. Returns True once the
        device is back in its prior (reading or merely connected) state.
        """
        await asyncio.to_thread(self._terminate_worker)
        if not await self.connect():
            return False
        if self.requires_calibration and not self._is_calibrated:
            if not await self.calibrate():
                return False
        if self._want_reading:
            return await self.start_data_reading()
        return True

    # ------------------------------------------------------------------
    #  Local mirror streams + sample pump
    # ------------------------------------------------------------------

    def _apply_stream_metadata(self, streams_meta: list[dict]) -> None:
        """Create/refresh local mirror streams from worker-reported metadata.

        Stream *objects* are stable across reconnects (the recording threads and
        health monitor hold references to them); only their channels/rate are
        refreshed. Sample counters are never reset, so they stay monotonic and
        the health monitor sees a clean recovery after a restore.
        """
        for meta in streams_meta:
            name = meta["name"]
            stream = self.streams.get(name)
            kind = meta.get("kind", DeviceStream.SIGNALS)
            if stream is None:
                stream = self._add_stream(name, kind=kind)
            stream.kind = kind
            stream.set_signals_info(meta.get("channels", []), meta.get("details") or None)
            stream.set_sampling_rate(meta.get("sampling_rate", 0.0))

    def _start_pump(self) -> None:
        if self._pump_running and self._pump_thread is not None and self._pump_thread.is_alive():
            return
        self._pump_running = True
        self._pump_thread = threading.Thread(
            target=self._pump_loop, daemon=True, name=f"Pump-{self.device_name}"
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
            # A pump that ended by itself (worker gone, queue closed) must not look
            # running, or a later _start_pump (e.g. after a soft restore) is skipped.
            if self._pump_thread is threading.current_thread():
                self._pump_running = False

    def _pump_samples(self) -> None:
        data_queue = self._data_queue
        if data_queue is None:
            return
        next_adopt = time.monotonic()
        while self._pump_running:
            if time.monotonic() >= next_adopt:
                # Helpers a plugin starts while streaming join the job too.
                self._adopt_worker_descendants()
                next_adopt = time.monotonic() + self.ADOPT_INTERVAL_S
            try:
                item = data_queue.get(timeout=0.2)
            except queue_mod.Empty:
                # No data: if the worker has died, stop pumping. The frozen
                # sample counters then trip the health monitor, which schedules
                # a restore (process recycle) through the orchestrator.
                if not self.worker_alive():
                    logger.warning(
                        "[%s] worker process exited; pump stopping", self.device_name
                    )
                    break
                continue
            except (OSError, ValueError):
                break

            if item is None:
                continue
            stream_name, payload = item
            if stream_name == ipc.DEVICE_STATUS:
                battery = payload.get("battery")
                with self._battery_lock:
                    self._battery = dict(battery) if battery else None
                continue
            stream = self.streams.get(stream_name)
            if stream is None:
                continue
            queue = stream.get_data_queue()
            if isinstance(payload, SampleBlock):
                queue.put(payload)
                stream.increment_sample_count(len(payload))
            else:  # items the worker could not join into a block
                for entry in payload:
                    queue.put(entry)
                    stream.increment_sample_count(len(entry) if isinstance(entry, SampleBlock) else 1)
