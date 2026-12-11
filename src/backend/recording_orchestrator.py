"""Recording Orchestrator - High-level facade for GUI/CLI integration.

This module provides a simplified, stateful API that orchestrates all backend
components including devices, recording, and health monitoring.
"""

import asyncio
import functools
import logging
import threading
from enum import Enum
from pathlib import Path
from typing import Callable, Optional, Dict

from .devices_controller import DevicesController
from .recording_controller import RecordingController
from .device_health_monitor import DeviceHealthMonitor
from .device_ipc import DeviceSpec
from ..plugins.devices.base_device import BaseDevice

logger = logging.getLogger(__name__)


def _then_pass_on_device_notices(method):
    """After a lifecycle call (also a failed one), hand the devices' messages to the user."""

    @functools.wraps(method)
    async def call(self, *args, **kwargs):
        try:
            return await method(self, *args, **kwargs)
        finally:
            self._pass_on_device_notices()

    return call


class SystemState(Enum):
    """Overall system state."""
    IDLE = "idle"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    CALIBRATING = "calibrating"
    STARTING = "starting"
    RECORDING = "recording"
    PAUSED = "paused"
    STOPPING = "stopping"
    DISCONNECTING = "disconnecting"
    ERROR = "error"


class RecordingOrchestrator:
    """High-level orchestrator for the entire recording system.
    
    This provides a simplified API for GUI/CLI to:
    - Manage devices
    - Control recording lifecycle with health monitoring
    - Monitor system state
    - Handle errors gracefully
    
    Typical workflow:
        1. add_device() - Add device instances
        2. connect_all() - Connect to all devices
        3. start_recording() - Start recording (also starts health monitoring)
        4. stop_recording() - Stop recording (also stops health monitoring)
        5. disconnect_all() - Disconnect from devices
    """
    
    def __init__(self, output_dir: str = None, health_check_interval_s: float = 3.0,
                 output_format: str = "csv", snirf: bool = False):
        """Initialize the recording orchestrator.
        
        Args:
            output_dir: Directory for recording output files
            output_format: How recordings are stored: "csv" (a CSV per stream and the
                session's markers and JSON files), "xdf" (one XDF file) or "hdf5" (an XDF file
                while recording, an HDF5 file built from it at stop)
            snirf: HDF5 only: also a SNIRF group for each fNIRS device (``fnirs_probe``)
            health_check_interval_s: Health check interval of devices without their
                own (``device.health_check_interval_s``, a device setting): a
                stream without samples for this long counts as stalled
        """
        self.devices_ctrl = DevicesController()
        self.devices_ctrl.on_device_step = self._notify_device_step
        self.output_dir = Path(output_dir) if output_dir else Path.cwd() / "recordings"
        self.recording_ctrl = RecordingController(self.devices_ctrl, str(self.output_dir), output_format, snirf)
        self.health_monitor = DeviceHealthMonitor(
            self.devices_ctrl,
            check_interval_s=health_check_interval_s
        )
        
        self.state = SystemState.IDLE
        self.health_check_interval_s = health_check_interval_s
        self._event_loop: Optional[asyncio.AbstractEventLoop] = None

        # Device names with a restore flow already scheduled/in-flight. Multiple
        # stalled streams of the same device must trigger only one restore.
        self._restoring_devices: set[str] = set()
        self._restoring_lock = threading.Lock()
        # The running restore flows, by device name (event-loop thread only);
        # stopping and disconnecting cancel them first (_cancel_restores).
        self._restore_tasks: dict[str, asyncio.Task] = {}

        # (device name, message) already passed to on_device_notice.
        self._notices_shown: set[tuple[str, str]] = set()

        # Optional callbacks for GUI/CLI updates
        self.on_state_change: Optional[Callable[[SystemState], None]] = None
        self.on_error: Optional[Callable[[str], None]] = None
        self.on_progress: Optional[Callable[[str, Dict], None]] = None
        self.on_device_stalled: Optional[Callable[[str, str], None]] = None
        self.on_device_recovered: Optional[Callable[[str, str], None]] = None
        self.on_restore_failed: Optional[Callable[[str], None]] = None
        self.on_restore_succeeded: Optional[Callable[[str], None]] = None
        self.on_preview_samples: Optional[Callable[[str, str, list[list[float]]], None]] = None
        self.on_device_notice: Optional[Callable[[str, str], None]] = None
        self.on_device_marker: Optional[Callable[[str, str, float, int, str], None]] = None
        self.on_stream_rate: Optional[Callable[[str, str, int, bool], None]] = None
        self.on_restore_attempt: Optional[Callable[[str, int, str], None]] = None

        self.recording_ctrl.set_preview_callback(self._handle_preview_samples)
        self.recording_ctrl.set_marker_callback(self._handle_device_marker)
        # Stall detection drives automatic restore, whether or not callbacks are set.
        self.health_monitor.set_callbacks(
            on_device_stalled=self._handle_device_stalled,
            on_device_recovered=self._handle_device_recovered,
            on_rate_low=self._handle_rate_low,
            on_rate_ok=self._handle_rate_ok,
        )
    
    def set_callbacks(
        self,
        on_state_change: Optional[Callable[[SystemState], None]] = None,
        on_error: Optional[Callable[[str], None]] = None,
        on_progress: Optional[Callable[[str, Dict], None]] = None,
        on_device_stalled: Optional[Callable[[str, str], None]] = None,
        on_device_recovered: Optional[Callable[[str, str], None]] = None,
        on_restore_failed: Optional[Callable[[str], None]] = None,
        on_restore_succeeded: Optional[Callable[[str], None]] = None,
        on_preview_samples: Optional[Callable[[str, str, list[list[float]]], None]] = None,
        on_device_notice: Optional[Callable[[str, str], None]] = None,
        on_device_marker: Optional[Callable[[str, str, float, int, str], None]] = None,
        on_stream_rate: Optional[Callable[[str, str, int, bool], None]] = None,
        on_restore_attempt: Optional[Callable[[str, int, str], None]] = None,
    ):
        """Set callback functions for system events.

        Args:
            on_state_change: Called when system state changes
            on_error: Called when an error occurs
            on_progress: Called for progress updates
            on_device_stalled: Called with (device_name, stream_name) when a stream stalls
            on_device_recovered: Called with (device_name, stream_name) when a stream resumes
            on_restore_failed: Called with (device_name) when the first restore attempt fails
            on_restore_succeeded: Called with (device_name) when a restore attempt succeeds
            on_preview_samples: Called with (device_name, stream_name, rows) batches
            on_device_notice: Called with (device_name, message) for a message the
                device wants the user to see (``BaseDevice._notify_user``), once per
                message and session
            on_device_marker: Called with (device_name, stream_name, timestamp, number,
                name) for each marker of a device's marker stream, once it is saved
                (timestamp on the shared clock, like the samples)
            on_stream_rate: Called with (device_name, stream_name, percent, low) when a
                stream becomes slow (``low``: below half its sampling rate; percent =
                measured / nominal) and when it is back to its rate (``low`` False)
            on_restore_attempt: Called with (device_name, attempt, outcome) after each
                reconnect attempt (outcome "soft", "recycle" or "failed"); whether it
                worked is told by on_device_recovered / on_restore_succeeded
        """
        if on_state_change:
            self.on_state_change = on_state_change
        if on_error:
            self.on_error = on_error
        if on_progress:
            self.on_progress = on_progress
        if on_device_stalled:
            self.on_device_stalled = on_device_stalled
        if on_device_recovered:
            self.on_device_recovered = on_device_recovered
        if on_restore_failed:
            self.on_restore_failed = on_restore_failed
        if on_restore_succeeded:
            self.on_restore_succeeded = on_restore_succeeded
        if on_preview_samples:
            self.on_preview_samples = on_preview_samples
        if on_device_notice:
            self.on_device_notice = on_device_notice
        if on_device_marker:
            self.on_device_marker = on_device_marker
        if on_stream_rate:
            self.on_stream_rate = on_stream_rate
        if on_restore_attempt:
            self.on_restore_attempt = on_restore_attempt
    
    def add_device(self, device: BaseDevice) -> bool:
        """Add a device to the system.
        
        Args:
            device: Device instance to add
            
        Returns:
            bool: True if added successfully
        """
        if self.state != SystemState.IDLE:
            self._notify_error(f"Cannot add devices while in state: {self.state.value}")
            return False

        name_error = self.devices_ctrl.device_name_error(device.device_name)
        if name_error:
            self._notify_error(name_error)
            return False

        result = self.devices_ctrl.add_device(device)
        if result:
            self._notify_progress(f"Added device: {device.device_name}", {})
        return result

    def add_device_spec(self, spec: DeviceSpec) -> bool:
        """Add a process-isolated device from a picklable spec.

        The real plugin is built inside a worker process (never in the GUI
        process), so a native driver crash can only take down that worker. This
        is the path the GUI uses.

        Args:
            spec: Device build recipe (module, class, name, kwargs, streams).

        Returns:
            bool: True if added successfully
        """
        if self.state != SystemState.IDLE:
            self._notify_error(f"Cannot add devices while in state: {self.state.value}")
            return False

        name_error = self.devices_ctrl.device_name_error(spec.device_name)
        if name_error:
            self._notify_error(name_error)
            return False

        result = self.devices_ctrl.add_device_spec(spec)
        if result:
            self._notify_progress(f"Added device: {spec.device_name}", {})
        return result

    def dispose(self) -> None:
        """Release process-isolation resources (worker processes, log listener).

        Safe to call from a synchronous context (e.g. before replacing the
        orchestrator or on app close). Idempotent. Workers still running get a
        short grace period to release their devices, so this can block for a
        few seconds: from the event loop use :meth:`dispose_async`.
        """
        try:
            self.devices_ctrl.shutdown()
        except Exception:
            logger.exception("Error disposing orchestrator")

    async def dispose_async(self) -> None:
        """:meth:`dispose` without blocking the event loop (and so the GUI)."""
        await asyncio.to_thread(self.dispose)

    @_then_pass_on_device_notices
    async def connect_all(self, auto_calibrate: bool = True) -> bool:
        """Connect all registered devices.

        All or nothing: if a device fails to connect (or, with
        ``auto_calibrate``, to calibrate), every device is disconnected again
        so no hardware stays held, and the state returns to IDLE (ERROR only
        if that clean-up fails too).

        Args:
            auto_calibrate: When True, auto-run calibration for devices that require it.

        Returns:
            bool: True if all devices connected (and calibrated) successfully
        """
        if self.state != SystemState.IDLE:
            self._notify_error(f"Cannot connect from state: {self.state.value}")
            return False

        if len(self.devices_ctrl.devices) == 0:
            self._notify_error("No devices added. Add devices first.")
            return False

        self._set_state(SystemState.CONNECTING)

        try:
            results = await self.devices_ctrl.connect()
        except Exception as e:
            self._notify_error(f"Connection error: {e}")
            await self._disconnect_after_failure()
            return False

        if not all(results.values()):
            failed = [name for name, success in results.items() if not success]
            self._notify_error(f"Failed to connect devices: {', '.join(failed)}")
            await self._disconnect_after_failure()
            return False

        self._set_state(SystemState.CONNECTED)
        self._notify_progress(
            f"All {len(results)} devices connected",
            {"devices": list(results.keys())}
        )

        devices_need_calibration = any(
            device.requires_calibration
            for device in self.devices_ctrl.devices
        )
        if devices_need_calibration and auto_calibrate:
            if not await self.calibrate_all():
                await self._disconnect_after_failure()
                return False
        elif devices_need_calibration:
            needs_calibration = [
                device.device_name
                for device in self.devices_ctrl.devices
                if device.requires_calibration and not device.is_calibrated()
            ]
            self._notify_progress(
                "Calibration required before recording",
                {"devices": needs_calibration}
            )
        return True

    @_then_pass_on_device_notices
    async def calibrate_all(self) -> bool:
        """Calibrate all devices that require calibration.

        If a device fails to calibrate, the devices stay connected and the
        state returns to CONNECTED, so calibration can be retried (or the
        devices disconnected).

        Returns:
            bool: True if all devices calibrated successfully
        """
        if self.state != SystemState.CONNECTED:
            self._notify_error(f"Cannot calibrate from state: {self.state.value}")
            return False
        
        # Check if any device needs calibration
        devices_need_calibration = [
            device for device in self.devices_ctrl.devices 
            if device.requires_calibration
        ]
        
        if not devices_need_calibration:
            self._notify_progress("No devices require calibration", {})
            return True
        
        self._set_state(SystemState.CALIBRATING)
        
        try:
            results = await self.devices_ctrl.calibrate()
            
            if all(results.values()):
                self._set_state(SystemState.CONNECTED)
                self._notify_progress(
                    f"All {len(results)} devices calibrated",
                    {"devices": list(results.keys())}
                )
                return True
            else:
                self._set_state(SystemState.CONNECTED)
                failed = [name for name, success in results.items() if not success]
                self._notify_error(f"Failed to calibrate devices: {', '.join(failed)}")
                return False
                
        except Exception as e:
            self._set_state(SystemState.ERROR)
            self._notify_error(f"Calibration error: {e}")
            return False
    
    @_then_pass_on_device_notices
    async def start_recording(
        self,
        file_prefix: str = "recording",
        session_info: Optional[Dict] = None,
        marker_names: Optional[Dict[int, str]] = None,
    ) -> bool:
        """Start recording from all connected devices.
        
        This also starts:
        - Data reading from all devices
        - Health monitoring

        All or nothing: if a device fails to start reading or the recording
        files can't be created, the devices that started are stopped again and
        the state returns to CONNECTED (ERROR only if stopping fails too).

        Args:
            file_prefix: Prefix for recording filenames (timestamp will be added)
            session_info: Extra facts saved in the session manifest, e.g.
                ``{"preset": name}`` (plain JSON values)
            marker_names: Marker number -> name, for the markers of devices'
                marker streams (the GUI passes its marker list)

        Returns:
            bool: True if recording started successfully
        """
        if self.state != SystemState.CONNECTED:
            self._notify_error(f"Cannot start recording from state: {self.state.value}")
            return False

        self._set_state(SystemState.STARTING)
        self._event_loop = asyncio.get_running_loop()

        try:
            # Step 1: Start reading from devices
            read_results = await self.devices_ctrl.start_reading()

            if not all(read_results.values()):
                failed = [name for name, success in read_results.items() if not success]
                self._notify_error(f"Failed to start reading: {', '.join(failed)}")
                await self._stop_reading_after_failure()
                return False

            self._notify_progress("Data reading started on all devices", {})

            # Step 2: Start recording
            # Creating the files (maybe on a slow or network folder) off the event loop.
            if not await asyncio.to_thread(self.recording_ctrl.start_recording, session_info, marker_names):
                self._notify_error("Failed to start recording")
                await self._stop_reading_after_failure()
                return False

            # Step 3: Start health monitoring
            self.health_monitor.start_monitoring()
            
            self._set_state(SystemState.RECORDING)
            self._notify_progress(
                "Recording started",
                {
                    "output_dir": str(self.output_dir),
                    "devices": len(read_results)
                }
            )
            return True
                
        except Exception as e:
            self._notify_error(f"Recording start error: {e}")
            # Unexpected: undo whatever was started, then report ERROR.
            self.health_monitor.stop_monitoring()
            if self.recording_ctrl.is_recording():
                self.recording_ctrl.stop_recording()
            await self._stop_reading_after_failure()
            self._set_state(SystemState.ERROR)
            return False
    
    async def stop_recording(self) -> bool:
        """Stop recording and device reading.
        
        This also stops health monitoring.
        
        Returns:
            bool: True if stopped successfully
        """
        if self.state not in (SystemState.RECORDING, SystemState.PAUSED):
            self._notify_error(f"Cannot stop recording from state: {self.state.value}")
            return False
        
        self._set_state(SystemState.STOPPING)
        
        try:
            # Step 1: Stop health monitoring
            self.health_monitor.stop_monitoring()
            # A restore in progress must not start a device again (or overlap
            # its stop): cancel it and wait until it has ended.
            await self._cancel_restores()

            # Step 2: Stop recording (joins its threads and flushes the files:
            # off the event loop, so the GUI keeps painting)
            rec_stopped = await asyncio.to_thread(self.recording_ctrl.stop_recording)
            
            # Step 3: Stop reading from devices
            read_results = await self.devices_ctrl.stop_reading()

            # Step 4: Finish the files (HDF5 output: build the .h5 from the .xdf; can take a while)
            if self.recording_ctrl.output_needs_completion():
                await self._complete_output()
            
            if rec_stopped and all(read_results.values()):
                self._set_state(SystemState.CONNECTED)
                duration = self.recording_ctrl.get_recording_duration()
                self._notify_progress(
                    "Recording stopped",
                    {"duration_seconds": duration}
                )
                return True
            else:
                self._set_state(SystemState.ERROR)
                self._notify_error("Error stopping recording")
                return False
                
        except Exception as e:
            self._set_state(SystemState.ERROR)
            self._notify_error(f"Stop recording error: {e}")
            return False

    async def _complete_output(self) -> None:
        """Build the session's final file off the event loop, reporting how far it got."""
        message = "Building the HDF5 file"
        self._notify_progress(message, {"step": "output", "status": "started", "fraction": 0.0})
        completed = await asyncio.to_thread(
            self.recording_ctrl.complete_output,
            lambda fraction: self._notify_progress(message, {"step": "output", "status": "started",
                                                             "fraction": fraction}),
        )
        self._notify_progress(message, {"step": "output", "status": "done" if completed else "failed",
                                        "fraction": 1.0})
        if not completed:
            self._notify_error("The HDF5 file could not be built; the recording is kept as an XDF file "
                               "(python -m src.recording_io.hdf5 FILE.xdf builds it later).")

    async def pause_recording(self) -> bool:
        """Pause recording writes while keeping acquisition active.

        Returns:
            bool: True if paused successfully
        """
        if self.state != SystemState.RECORDING:
            self._notify_error(f"Cannot pause recording from state: {self.state.value}")
            return False

        paused = self.recording_ctrl.pause_recording()
        if not paused:
            self._notify_error("Failed to pause recording")
            return False

        self._set_state(SystemState.PAUSED)
        self._notify_progress("Recording paused", {})
        return True

    async def resume_recording(self) -> bool:
        """Resume recording writes after pause.

        Returns:
            bool: True if resumed successfully
        """
        if self.state != SystemState.PAUSED:
            self._notify_error(f"Cannot resume recording from state: {self.state.value}")
            return False

        resumed = self.recording_ctrl.resume_recording()
        if not resumed:
            self._notify_error("Failed to resume recording")
            return False

        self._set_state(SystemState.RECORDING)
        self._notify_progress("Recording resumed", {})
        return True
    
    async def disconnect_all(self) -> bool:
        """Disconnect all devices.
        
        Returns:
            bool: True if all disconnected successfully
        """
        if self.state in (SystemState.RECORDING, SystemState.PAUSED):
            self._notify_error("Stop recording before disconnecting")
            return False
        
        if self.state == SystemState.IDLE:
            self._notify_error("Already disconnected")
            return True
        
        self._set_state(SystemState.DISCONNECTING)

        try:
            await self._cancel_restores()
            results = await self.devices_ctrl.disconnect()

            if all(results.values()):
                self._set_state(SystemState.IDLE)
                self._notify_progress(
                    "All devices disconnected",
                    {"devices": list(results.keys())}
                )
                return True
            else:
                self._set_state(SystemState.ERROR)
                failed = [name for name, success in results.items() if not success]
                self._notify_error(f"Failed to disconnect: {', '.join(failed)}")
                return False
                
        except Exception as e:
            self._set_state(SystemState.ERROR)
            self._notify_error(f"Disconnection error: {e}")
            return False
    
    async def shutdown(self) -> bool:
        """Gracefully shutdown the entire system.
        
        Stops recording if active, then disconnects all devices.
        
        Returns:
            bool: True if shutdown successful
        """
        try:
            # Stop recording if active
            if self.state in (SystemState.RECORDING, SystemState.PAUSED):
                await self.stop_recording()
            
            # Disconnect all devices
            if self.state == SystemState.CONNECTED:
                await self.disconnect_all()
            
            self._set_state(SystemState.IDLE)
            self._notify_progress("System shutdown complete", {})
            return True

        except Exception as e:
            self._notify_error(f"Shutdown error: {e}")
            return False
        finally:
            await self.dispose_async()
    
    # Status and monitoring methods
    
    def get_state(self) -> SystemState:
        """Get current system state.
        
        Returns:
            SystemState: Current state
        """
        return self.state
    
    def add_marker(self, timestamp: float, marker_type: str, number: int, name: str) -> None:
        """Append a marker or note to the session markers CSV.

        Must be called from the GUI thread only. No-op outside RECORDING/PAUSED.
        """
        if self.state not in (SystemState.RECORDING, SystemState.PAUSED):
            return
        self.recording_ctrl.append_marker(timestamp, marker_type, number, name)

    def get_devices_status(self) -> Dict:
        """Get status of all devices.
        
        Returns:
            dict: Device status information
        """
        devices = []
        calibration_pending = []
        for device in self.devices_ctrl.devices:
            streams = []
            for stream in device.get_streams().values():
                names, _ = stream.get_signals_info()
                streams.append({
                    "name": stream.name,
                    "kind": stream.kind,
                    "channels": list(names),
                    "sampling_rate": stream.get_sampling_rate(),
                    "sample_count": stream.get_sample_count(),
                })
            device_status = {
                "name": device.device_name,
                "requires_calibration": device.requires_calibration,
                "is_calibrated": device.is_calibrated(),
                "calibration_report": device.get_calibration_report(),
                "battery": device.get_battery(),
                "is_connected": device.is_connected(),
                "is_reading": device.is_reading(),
                "streams": streams,
            }
            if device.requires_calibration and not device.is_calibrated():
                calibration_pending.append(device.device_name)
            devices.append(device_status)

        return {
            "total": len(self.devices_ctrl.devices),
            "connected": len(self.devices_ctrl.get_connected_devices()),
            "reading": len(self.devices_ctrl.get_reading_devices()),
            "calibration_pending": calibration_pending,
            "devices": devices,
        }
    
    def get_recording_stats(self) -> Dict:
        """Get recording statistics.
        
        Returns:
            dict: Recording stats (duration, etc.)
        """
        if self.state in (SystemState.RECORDING, SystemState.PAUSED):
            return {
                "is_recording": True,
                "is_paused": self.recording_ctrl.is_paused(),
                "duration_seconds": self.recording_ctrl.get_recording_duration(),
                "output_dir": str(self.output_dir),
                "output_format": self.recording_ctrl.output_format,
            }
        return {"is_recording": False}
    
    def get_health_status(self) -> Dict[tuple[str, str], bool]:
        """Get health status of all streams.

        Returns:
            dict: (device_name, stream_name) -> health status (True=healthy, False=stalled)
        """
        return self.health_monitor.get_all_status()
    
    def print_status_report(self):
        """Log a comprehensive status report."""
        device_status = self.get_devices_status()
        lines = [
            "Recording System Status Report",
            f"State: {self.state.value}",
            (
                f"Devices: {device_status['total']} total, "
                f"{device_status['connected']} connected, "
                f"{device_status['reading']} reading"
            ),
        ]

        if self.state in (SystemState.RECORDING, SystemState.PAUSED):
            stats = self.get_recording_stats()
            lines.append(f"Recording: {stats['duration_seconds']:.1f}s")
            if stats.get("is_paused"):
                lines.append("Status: PAUSED")
            lines.append(f"Output: {stats['output_dir']}")

            lines.append("Stream Health:")
            for (device_name, stream_name), is_healthy in self.get_health_status().items():
                status = "Healthy" if is_healthy else "STALLED"
                lines.append(f"  {device_name}/{stream_name}: {status}")

        logger.info("\n".join(lines))
    
    # Private helper methods
    
    def _set_state(self, new_state: SystemState):
        """Update state and notify callback."""
        old_state = self.state
        self.state = new_state
        if self.on_state_change:
            try:
                self.on_state_change(new_state)
            except Exception:
                logger.exception("State change callback error")

    def _notify_error(self, message: str):
        """Notify error callback and log at ERROR (which raises a GUI popup)."""
        if self.on_error:
            try:
                self.on_error(message)
            except Exception:
                logger.exception("Error callback error")
        logger.error(message)

    def _notify_device_step(self, device_name: str, step: str, status: str) -> None:
        """Pass a device's step on as progress: details ``{"device", "step", "status"}``
        (see ``DevicesController.on_device_step``)."""
        logger.debug("[%s] %s %s", device_name, step, status)
        if self.on_progress:
            try:
                self.on_progress(
                    f"{device_name}: {step} {status}",
                    {"device": device_name, "step": step, "status": status},
                )
            except Exception:
                logger.exception("Progress callback error")

    def _notify_progress(self, message: str, details: Dict):
        """Notify progress callback."""
        if self.on_progress:
            try:
                self.on_progress(message, details)
            except Exception:
                logger.exception("Progress callback error")
        logger.info(message)
    
    async def _disconnect_after_failure(self) -> None:
        """Undo a failed connect: disconnect every device so no hardware stays held.

        Devices whose connect failed are disconnected too, so they release
        anything half-opened (and their worker processes end). The state
        returns to IDLE, or ERROR if a device can't be disconnected.
        """
        self._set_state(SystemState.DISCONNECTING)
        try:
            results = await self.devices_ctrl.disconnect()
            failed = [name for name, success in results.items() if not success]
        except Exception:
            logger.exception("Error disconnecting devices after a failure")
            failed = [device.device_name for device in self.devices_ctrl.devices]
        if failed:
            self._set_state(SystemState.ERROR)
            self._notify_error(f"Could not disconnect {', '.join(failed)} after the failure")
        else:
            self._set_state(SystemState.IDLE)

    async def _stop_reading_after_failure(self) -> None:
        """Undo a failed start: stop the devices that started reading.

        The state returns to CONNECTED, or ERROR if a device can't be stopped.
        """
        try:
            results = await self.devices_ctrl.stop_reading(self.devices_ctrl.get_reading_devices())
            failed = [name for name, success in results.items() if not success]
        except Exception:
            logger.exception("Error stopping devices after a failed start")
            failed = [device.device_name for device in self.devices_ctrl.get_reading_devices()]
        if failed:
            self._set_state(SystemState.ERROR)
            self._notify_error(f"Could not stop {', '.join(failed)} after the failed start")
        else:
            self._set_state(SystemState.CONNECTED)

    def _handle_device_stalled(self, device_name: str, stream_name: str):
        """Handle stream stalled event from health monitor."""
        self.recording_ctrl.append_event("stalled", f"{device_name}/{stream_name}")
        self._notify_error(
            f"Stream {device_name}/{stream_name} stopped receiving data. "
            f"Check the connection or restart the device"
        )
        # Restore is per device (one connection); dedup across streams.
        self._schedule_device_restore(device_name)
        if self.on_device_stalled:
            try:
                self.on_device_stalled(device_name, stream_name)
            except Exception:
                logger.exception("Device stalled callback error")

    def _handle_device_recovered(self, device_name: str, stream_name: str):
        """Handle stream recovered event from health monitor."""
        self.recording_ctrl.append_event("recovered", f"{device_name}/{stream_name}")
        self._notify_progress(f"Stream {device_name}/{stream_name} recovered", {})
        if self.on_device_recovered:
            try:
                self.on_device_recovered(device_name, stream_name)
            except Exception:
                logger.exception("Device recovered callback error")

    def _handle_rate_low(self, device_name: str, stream_name: str, measured_hz: float, nominal_hz: float):
        """A stream delivers far fewer samples than its rate: log and record it.

        No reconnect: the data still flows, and a reconnect would lose more.
        """
        percent = round(100 * measured_hz / nominal_hz)
        logger.warning(
            "Stream %s/%s delivers only %.3g Hz, %d%% of its %.3g Hz sampling rate",
            device_name, stream_name, measured_hz, percent, nominal_hz,
        )
        self.recording_ctrl.append_event("rate_low", f"{device_name}/{stream_name}", percent)
        self._notify_stream_rate(device_name, stream_name, percent, True)

    def _handle_rate_ok(self, device_name: str, stream_name: str, measured_hz: float, nominal_hz: float):
        """A slow stream is back to (nearly) its sampling rate."""
        percent = round(100 * measured_hz / nominal_hz)
        logger.info(
            "Stream %s/%s is back to %.3g Hz (%d%% of its sampling rate)",
            device_name, stream_name, measured_hz, percent,
        )
        self.recording_ctrl.append_event("rate_ok", f"{device_name}/{stream_name}", percent)
        self._notify_stream_rate(device_name, stream_name, percent, False)

    def _notify_stream_rate(self, device_name: str, stream_name: str, percent: int, low: bool) -> None:
        if self.on_stream_rate:
            try:
                self.on_stream_rate(device_name, stream_name, percent, low)
            except Exception:
                logger.exception("Stream rate callback error")

    def _handle_restore_failed(self, device_name: str):
        """Handle the first failed restore attempt for a device."""
        self._notify_error(
            f"Restore connection with {device_name} failed. "
            f"Check the device connection or restart it"
        )
        if self.on_restore_failed:
            try:
                self.on_restore_failed(device_name)
            except Exception:
                logger.exception("Restore failed callback error")

    def _handle_restore_succeeded(self, device_name: str):
        """Handle a successful device restore."""
        if self.on_restore_succeeded:
            try:
                self.on_restore_succeeded(device_name)
            except Exception:
                logger.exception("Restore succeeded callback error")

    def _pass_on_device_notices(self) -> None:
        """Hand the devices' messages for the user to on_device_notice, once each."""
        for device in list(self.devices_ctrl.devices):
            for message in device.take_user_notices():
                key = (device.device_name, message)
                if key in self._notices_shown:
                    continue  # e.g. repeated by a reconnect
                self._notices_shown.add(key)
                if self.on_device_notice:
                    try:
                        self.on_device_notice(device.device_name, message)
                    except Exception:
                        logger.exception("Device notice callback error")

    def _handle_device_marker(self, device_name: str, stream_name: str, timestamp: float, number: int, name: str):
        """A device marker was saved (recording thread): pass it on."""
        if self.on_device_marker:
            try:
                self.on_device_marker(device_name, stream_name, timestamp, number, name)
            except Exception:
                logger.exception("Device marker callback error")

    def _handle_preview_samples(self, device_name: str, stream_name: str, rows: list[list[float]]):
        """Handle batched preview samples from recording controller."""
        if self.on_preview_samples:
            try:
                self.on_preview_samples(device_name, stream_name, rows)
            except Exception:
                logger.exception("Preview samples callback error")

    def _schedule_device_restore(self, device_name: str):
        """Schedule device restore on the orchestrator event loop.

        Restore is keyed by device: if a restore is already scheduled/in-flight
        for this device (e.g. because several of its streams stalled at once),
        further requests are ignored until it completes. Nothing is scheduled
        once recording is no longer active (e.g. while stopping).
        """
        if not self._event_loop or not self._event_loop.is_running():
            logger.warning("Cannot restore %s: event loop not available", device_name)
            return
        if not self._recording_active():
            return

        with self._restoring_lock:
            if device_name in self._restoring_devices:
                return
            self._restoring_devices.add(device_name)

        def _create_task():
            # Runs later on the event loop: recording may have stopped since.
            if not self._recording_active():
                with self._restoring_lock:
                    self._restoring_devices.discard(device_name)
                return
            task = asyncio.create_task(self._restore_until_recovered(device_name))
            self._restore_tasks[device_name] = task
            task.add_done_callback(lambda t: self._on_restore_task_done(device_name, t))

        self._event_loop.call_soon_threadsafe(_create_task)

    # How each reconnect attempt ended, as written to the markers CSV.
    _RECONNECT_OUTCOMES = {"soft": "soft restore", "recycle": "worker restart", None: "failed"}

    def _recording_active(self) -> bool:
        return self.state in (SystemState.RECORDING, SystemState.PAUSED)

    def _on_restore_task_done(self, device_name: str, task: asyncio.Task):
        """Clear the in-flight flag and log unhandled restore task exceptions."""
        with self._restoring_lock:
            self._restoring_devices.discard(device_name)
        if self._restore_tasks.get(device_name) is task:
            del self._restore_tasks[device_name]
        if task.cancelled():
            logger.info("Restore of %s cancelled", device_name)
            return
        try:
            task.result()
        except Exception:
            logger.exception("Device restore task error")

    async def _cancel_restores(self) -> None:
        """Cancel the restore flows in progress and wait until they have ended.

        Cancelling releases the device lock held by a restore attempt, so the
        stop or disconnect that follows can't overlap it. (A worker RPC that was
        already sent still completes in the worker before the next one runs.)
        """
        tasks = list(self._restore_tasks.values())
        if not tasks:
            return
        logger.info("Cancelling restore of %s", ", ".join(self._restore_tasks))
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _device_streams_healthy(self, device_name: str) -> bool:
        """True iff the health monitor reports all of a device's streams healthy.

        Restore is per device (one connection), so all of its streams resume
        together; requiring every tracked stream to be healthy avoids declaring
        success while one stream is still stalled.
        """
        statuses = self.health_monitor.get_all_status()
        device_states = [
            healthy for (dev, _stream), healthy in statuses.items() if dev == device_name
        ]
        return bool(device_states) and all(device_states)

    async def _wait_for_recovery(self, device_name: str, timeout: float) -> bool:
        """Poll the health monitor until the device's streams recover or timeout."""
        poll = 0.5
        waited = 0.0
        while waited < timeout:
            if not self._recording_active():
                return False
            if self._device_streams_healthy(device_name):
                return True
            await asyncio.sleep(poll)
            waited += poll
        return self._device_streams_healthy(device_name)

    async def _restore_until_recovered(self, device_name: str):
        """Reconnect a device, retrying until the health monitor confirms recovery.

        A mechanical reconnect can report success while no data is actually
        flowing, so success is decided by the health monitor (sample counts rising
        again), not by ``attempt_device_restore``'s return value. When a soft
        restore reported success but no data came back (e.g. a driver stuck in a
        bad state), the next attempt starts a fresh worker process instead.
        """
        # Long enough for the device's slowest stream to deliver a sample again.
        recovery_wait = max(
            self.devices_ctrl.connection_restore_interval,
            2 * self.health_monitor.device_stall_timeout(device_name),
        )
        attempt = 0
        force_recycle = False
        while True:
            # Stop retrying once recording is no longer active.
            if not self._recording_active():
                logger.info(
                    "Aborting restore of %s: state=%s", device_name, self.state.value
                )
                return

            # Already healthy (e.g. a transient blip recovered on its own).
            if self._device_streams_healthy(device_name):
                self._handle_restore_succeeded(device_name)
                return

            attempt += 1
            try:
                outcome = await self.devices_ctrl.attempt_device_restore(
                    device_name, force_recycle=force_recycle
                )
            finally:
                self._pass_on_device_notices()
            logger.info(
                "Restore attempt %d for %s (%s); awaiting health-monitor confirmation",
                attempt,
                device_name,
                outcome or "failed",
            )
            self.recording_ctrl.append_event(
                "reconnect", f"{device_name}: {self._RECONNECT_OUTCOMES.get(outcome, outcome)}", attempt
            )
            if self.on_restore_attempt:
                try:
                    self.on_restore_attempt(device_name, attempt, outcome or "failed")
                except Exception:
                    logger.exception("Restore attempt callback error")

            if await self._wait_for_recovery(device_name, recovery_wait):
                logger.info(
                    "Health monitor confirmed %s recovered after %d attempt(s)",
                    device_name,
                    attempt,
                )
                self._handle_restore_succeeded(device_name)
                return

            # The device said it was back but no data came: a soft restore can't
            # fix it, so try a fresh worker process next.
            force_recycle = outcome == "soft"
            if force_recycle:
                logger.warning(
                    "%s reported restored but sends no data; restarting its worker next",
                    device_name,
                )

            # Not recovered: notify once per outage, on the first failed attempt.
            if attempt == 1:
                self._handle_restore_failed(device_name)

            max_attempts = self.devices_ctrl.max_restore_attempts
            if max_attempts and attempt >= max_attempts:
                logger.error(
                    "Giving up restoring %s after %d attempts", device_name, attempt
                )
                self.recording_ctrl.append_event("reconnect_gave_up", device_name, attempt)
                return

