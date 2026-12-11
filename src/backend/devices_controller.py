import asyncio
import logging
import multiprocessing
import threading
from typing import Callable

from ..logging_setup import start_log_listener
from ..naming import name_problem
from ..plugins.devices.base_device import BaseDevice
from .device_ipc import DeviceSpec
from .device_proxy import DeviceProxy

logger = logging.getLogger(__name__)


class DevicesController:
    """Controller for managing multiple device instances.

    This controller:
    - Maintains a registry of device instances
    - Provides lifecycle methods that operate on all devices
    - Allows adding/removing devices dynamically

    Devices added via :meth:`add_device_spec` run inside isolated worker
    processes (``DeviceProxy``); the controller owns the spawn context and the
    shared log queue/listener that carries worker log records into the parent.
    """

    connection_restore_interval = 5  # seconds to wait before retrying connection restore
    max_restore_attempts = 0  # 0 = retry until the device reconnects

    def __init__(self):
        """Initialize the devices controller."""
        self.devices: list[BaseDevice] = []

        # Process isolation infrastructure (shared by every device worker).
        self._mp_context = multiprocessing.get_context("spawn")
        self._log_queue = self._mp_context.Queue()
        self._log_level = logging.getLogger().getEffectiveLevel()
        self._log_listener = start_log_listener(self._log_queue)

        # device_name -> lock serializing that device's lifecycle calls (see _lock).
        self._device_locks: dict[str, asyncio.Lock] = {}

        # Called as (device_name, step, status) around each device's call in a
        # fan-out, so a progress display can show every device: step "connect",
        # "calibrate", "start", "stop" or "disconnect"; status "started", then
        # "done" or "failed". The orchestrator passes it on as progress.
        self.on_device_step: Callable[[str, str, str], None] | None = None

    def add_device_spec(self, spec: DeviceSpec) -> bool:
        """Add a device that runs in an isolated worker process.

        This is the standard path: the real plugin (and its driver DLLs) is
        built inside the worker, never in this process, so a native crash can
        only take down the worker.
        """
        proxy = DeviceProxy(spec, self._mp_context, self._log_queue, self._log_level)
        return self.add_device(proxy)

    def shutdown(self) -> None:
        """End all device workers and stop the log listener.

        A worker still running gets a short grace period to let its plugin
        release the device first (``DeviceProxy.shutdown_worker``); all
        workers get it at the same time, so N stuck devices cost one grace
        period, not N.
        """
        def end_worker(device):
            try:
                device.shutdown_worker()
            except Exception:
                logger.exception("Error ending the worker of %s", device.device_name)

        threads = [
            threading.Thread(target=end_worker, args=(device,), daemon=True,
                             name=f"Shutdown-{device.device_name}")
            for device in self.devices
            if hasattr(device, "shutdown_worker")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if self._log_listener is not None:
            try:
                self._log_listener.stop()
            except Exception:
                pass
            self._log_listener = None

    def device_name_error(self, name: str) -> str | None:
        """Return why ``name`` can't be used for a new device, or None if it can.

        Device names go into the recording file names and key restore, health
        and preview by device, so they must be valid (see ``src.naming``) and
        unique ignoring case.
        """
        problem = name_problem(name)
        if problem:
            return f"Device name '{name}' {problem}"
        if any(device.device_name.casefold() == name.casefold() for device in self.devices):
            return (
                f"Device name '{name}' is already used "
                "(device names must be unique, ignoring case)"
            )
        return None

    def add_device(self, device: BaseDevice) -> bool:
        """Add a device to the controller.

        Args:
            device: Device instance (must inherit from BaseDevice)

        Returns:
            bool: True if added successfully, False otherwise
        """
        if device in self.devices:
            logger.warning("Device %s already registered", device.device_name)
            return False

        error = self.device_name_error(device.device_name)
        if error:
            logger.error(error)
            return False

        self.devices.append(device)
        logger.info("Added device: %s", device.device_name)
        return True
    
    def _lock(self, device: BaseDevice) -> asyncio.Lock:
        """The lock that keeps lifecycle calls on one device from overlapping.

        Every fan-out operation and every restore attempt holds it while it
        runs, so e.g. a restore and a Stop never interleave on a device.
        """
        return self._device_locks.setdefault(device.device_name, asyncio.Lock())

    def _report_step(self, device_name: str, step: str, status: str) -> None:
        if self.on_device_step is None:
            return
        try:
            self.on_device_step(device_name, step, status)
        except Exception:
            logger.exception("Device step callback error")

    async def _fan_out(self, devices: list[BaseDevice], method: str, doing: str, step: str) -> dict[str, bool]:
        """Call ``device.<method>()`` on all ``devices`` concurrently.

        Each call is reported to ``on_device_step`` as ``step`` started, then
        done or failed.

        Returns:
            dict: device_name -> success; a call that raised (or was cancelled) is False
        """

        async def call(device: BaseDevice):
            async with self._lock(device):
                self._report_step(device.device_name, step, "started")
                succeeded = False
                try:
                    result = await getattr(device, method)()
                    succeeded = bool(result)
                    return result
                finally:
                    self._report_step(device.device_name, step, "done" if succeeded else "failed")

        results_list = await asyncio.gather(*(call(d) for d in devices), return_exceptions=True)
        results = {}
        for device, result in zip(devices, results_list):
            if isinstance(result, BaseException):
                logger.error("Error %s %s: %r", doing, device.device_name, result)
                result = False
            results[device.device_name] = bool(result)
        return results

    async def connect(self) -> dict[str, bool]:
        """Connect all registered devices asynchronously.
        
        Returns:
            dict: Dictionary of device_name -> success status
        """
        logger.info("Connecting all devices...")
        results = await self._fan_out(self.devices, "connect", "connecting", "connect")
        logger.info("Connected %d/%d devices", sum(results.values()), len(results))
        return results
    
    async def disconnect(self) -> dict[str, bool]:
        """Disconnect all registered devices asynchronously.
        
        Returns:
            dict: Dictionary of device_name -> success status
        """
        logger.info("Disconnecting all devices...")
        results = await self._fan_out(self.devices, "disconnect", "disconnecting", "disconnect")
        logger.info("Disconnected %d/%d devices", sum(results.values()), len(results))
        return results
    
    async def calibrate(self) -> dict[str, bool]:
        """Calibrate all registered devices that require calibration asynchronously.
        
        Returns:
            dict: Dictionary of device_name -> success status
        """
        devices_to_calibrate = [d for d in self.devices if d.requires_calibration]
        if not devices_to_calibrate:
            logger.info("No devices require calibration")
            return {}

        logger.info("Calibrating %d devices...", len(devices_to_calibrate))
        results = await self._fan_out(devices_to_calibrate, "calibrate", "calibrating", "calibrate")
        logger.info("Calibrated %d/%d devices", sum(results.values()), len(results))
        return results
    
    async def start_reading(self) -> dict[str, bool]:
        """Start reading on all registered devices asynchronously.
        
        Returns:
            dict: Dictionary of device_name -> success status
        """
        logger.info("Starting reading on all devices...")
        results = await self._fan_out(self.devices, "start_data_reading", "starting reading on", "start")
        logger.info("Started reading on %d/%d devices", sum(results.values()), len(results))
        return results
    
    async def stop_reading(self, devices: list[BaseDevice] | None = None) -> dict[str, bool]:
        """Stop reading on the given devices (default: all registered) asynchronously.

        Returns:
            dict: Dictionary of device_name -> success status
        """
        devices = self.devices if devices is None else list(devices)
        logger.info("Stopping reading on %d devices...", len(devices))
        results = await self._fan_out(devices, "stop_data_reading", "stopping reading on", "stop")
        logger.info("Stopped reading on %d/%d devices", sum(results.values()), len(results))
        return results

    async def attempt_device_restore(self, device_name: str, force_recycle: bool = False) -> str | None:
        """Make a single mechanical reconnect attempt for one device.

        For process-isolated devices (``DeviceProxy``) this does a cheap in-worker
        soft restore (if the worker is still alive) or, if that fails or the worker
        has crashed, recycles the whole worker process — a fresh process cannot
        inherit corrupted driver state or a native crash. With ``force_recycle``
        the soft restore is skipped: the orchestrator asks for that when a soft
        restore reported success but no data came back. Plain in-process devices
        always use ``restore_connection``.

        This performs exactly one attempt and applies no retry/success policy: the
        orchestrator drives retries and decides success via the health monitor.

        The attempt holds the device's lock, so it never overlaps another
        lifecycle call on that device. Cancelling it (as stopping does) releases
        the lock at once.

        Returns:
            ``"soft"`` if a soft restore reported success, ``"recycle"`` if a fresh
            worker was started and the session replayed, None if neither worked.
            Only *mechanical* success: the health monitor decides recovery.
        """
        device = next((d for d in self.devices if d.device_name == device_name), None)
        if device is None:
            logger.warning("Device not found for restore: %s", device_name)
            return None

        is_isolated = hasattr(device, "recycle")
        async with self._lock(device):
            try:
                if is_isolated:
                    if not force_recycle and device.worker_alive() and await device.restore_connection():
                        logger.info("Restored %s (in-worker)", device_name)
                        return "soft"
                    if await device.recycle():
                        logger.info("Restored %s (process recycle)", device_name)
                        return "recycle"
                elif await device.restore_connection():
                    logger.info("Restored connection to %s", device_name)
                    return "soft"
            except Exception:
                logger.exception("Error restoring device %s", device_name)
        return None

    def get_connected_devices(self):
        """Get list of connected devices.
        
        Returns:
            list: List of connected device instances
        """
        return [device for device in self.devices if device.is_connected()]
    
    def get_reading_devices(self):
        """Get list of devices currently reading.
        
        Returns:
            list: List of reading device instances
        """
        return [device for device in self.devices if device.is_reading()]