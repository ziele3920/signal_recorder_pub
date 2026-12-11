import asyncio
import logging
import time
from pathlib import Path

from PyQt6.QtCore import QTimer, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QMainWindow, QStackedWidget, QVBoxLayout, QWidget

from src import shared_clock
from src.backend.device_ipc import DeviceSpec
from src.backend.plugins_manager import PluginsManager
from src.backend.recording_orchestrator import RecordingOrchestrator, SystemState
from src.gui.bridge.log_bridge import LogSignalEmitter, gui_safe
from src.gui.bridge.orchestrator_bridge import OrchestratorBridge

logger = logging.getLogger(__name__)
from src.gui.models.presets import RecordingPreset
from src.gui.services.device_health import RateMeter, device_health
from src.gui.services.experiment_launcher import ExperimentLauncher
from src.gui.services.preset_check import start_problem
from src.gui.services.preset_store import PresetStore, PresetStoreError
from src.gui.views.calibration_view import CalibrationView
from src.gui.views.config_view import ConfigView
from src.gui.views.home_view import HomeView
from src.gui.views.recording_view import RecordingView
from src.gui.widgets.header_bar import HeaderBar
from src.gui.widgets.session_progress import SessionProgressPanel
from src.ui_common.icons import device_icon
from src.ui_common.ui_state import CONFIG_DIR, UiState
from src.ui_common.widgets import dialogs
from src.ui_common.widgets.toasts import ToastHost

# The window's size and layout, per checkout (gitignored).
UI_STATE_FILE = CONFIG_DIR / "ui_state.local.ini"


class MainWindow(QMainWindow):
    """Main application window with four workflow views.

    The configurations list (HomeView) comes first; Add/Edit opens the editor
    (ConfigView), Start goes through calibration (if needed) to recording, and
    every end of a session returns to the list.
    """

    VIEW_HOME = 0
    VIEW_CONFIG = 1
    VIEW_CALIBRATION = 2
    VIEW_RECORDING = 3
    # How long the experiment waits for every device's first samples.
    EXPERIMENT_DATA_TIMEOUT_S = 15.0

    def __init__(self, log_emitter: LogSignalEmitter | None = None):
        super().__init__()

        self.setWindowTitle("Signal Recorder")
        self.resize(1500, 900)

        self.preset_store = PresetStore()
        self.ui_state = UiState(UI_STATE_FILE)
        self.plugins_manager = PluginsManager()
        self.bridge = OrchestratorBridge()

        # Surface ERROR+ log records (from any thread) as popups.
        if log_emitter is not None:
            log_emitter.record.connect(self._on_log_popup)

        self.orchestrator: RecordingOrchestrator | None = None
        self._active_preset: RecordingPreset | None = None
        self._run_switches: dict[str, bool] = {}  # devices switched on the list for the running session
        # Keyed by (device_name, stream_name).
        self._stream_signal_names: dict[tuple[str, str], list[str]] = {}
        self._stream_signal_keys: dict[tuple[str, str], list[str]] = {}
        self._last_error_message: str | None = None
        # Single enumerated error window state.
        self._error_dialog: dialogs.MessageDialog | None = None
        self._error_messages: list[str] = []
        self._error_has_critical = False
        # Devices being reconnected -> {"attempt": n or None, "since": wall time of the stall}
        # (the banner and the chips); slow streams -> percent of their rate; measured rates.
        self._reconnecting: dict[str, dict] = {}
        self._slow_streams: dict[tuple[str, str], int] = {}
        self._rate_meter = RateMeter()
        # When the note being typed was started: (shared clock, wall clock).
        self._note_time: tuple[float, float] | None = None
        self._startup_task: asyncio.Task | None = None
        # Which flow the progress panel shows: "start" (connect, start), "stop"
        # (stop, go back, close) or None; each flow closes only its own.
        self._progress_owner: str | None = None
        # Close-on-X disposal is async: _closing guards against repeated clicks
        # while it runs; _cleanup_done lets the final self.close() through.
        self._closing = False
        self._cleanup_done = False

        # The session's experiment (Session Settings): started once every recording
        # device shows data, or after EXPERIMENT_DATA_TIMEOUT_S anyway.
        self._experiment = ExperimentLauncher()
        self._experiment_pending: str | None = None
        self._experiment_waiting_for: set[str] = set()
        self._experiment_timer = QTimer(self)
        self._experiment_timer.setSingleShot(True)
        self._experiment_timer.timeout.connect(self._on_experiment_wait_timeout)

        # The header bar over the screens; toasts float in the bottom-right corner.
        self.header = HeaderBar()
        self.stack = QStackedWidget()
        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(0, 0, 0, 0)
        central_layout.setSpacing(0)
        central_layout.addWidget(self.header)
        central_layout.addWidget(self.stack, stretch=1)
        self.setCentralWidget(central)
        self.toasts = ToastHost(central)
        # Every device's progress while a session starts or ends (over the screens).
        self.progress_panel = SessionProgressPanel(central, blocks=[self.header, self.stack])
        self.progress_panel.cancel_requested.connect(self._cancel_startup)

        self.home_view = HomeView()
        self.config_view = ConfigView()
        self.calibration_view = CalibrationView()
        self.recording_view = RecordingView()
        self.recording_view.set_side_panel_visible(self.ui_state.flag("recording_side_panel", True))
        self.recording_view.set_frame_rate(self.ui_state.number("plot_frame_rate", 0))
        self.recording_view.set_grid(self.ui_state.flag("plot_grid", True))
        self.recording_view.set_plot_view(self.ui_state.text("plot_view", "grid"))

        self.stack.addWidget(self.home_view)
        self.stack.addWidget(self.config_view)
        self.stack.addWidget(self.calibration_view)
        self.stack.addWidget(self.recording_view)

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(1000)
        self._status_timer.timeout.connect(self._refresh_runtime_status)

        self._wire_view_signals()
        self._wire_bridge_signals()

        self._load_plugins()
        self._reload_presets()
        # An unreadable presets file (or entry) is left as it is; tell the user.
        for problem in self.preset_store.problems():
            logger.error(problem)

        self._switch_view(self.VIEW_HOME)
        self._restore_window()

    def _restore_window(self) -> None:
        """Open where and as large as the user left the window (else the default size)."""
        geometry = self.ui_state.window_geometry()
        if geometry is not None:
            self.restoreGeometry(geometry)

    def _remember_window(self) -> None:
        self.ui_state.set_window_geometry(self.saveGeometry())

    def _wire_view_signals(self) -> None:
        self.home_view.add_requested.connect(self._add_configuration)
        self.home_view.edit_requested.connect(self._edit_configuration)
        self.home_view.start_requested.connect(self._start_configuration)
        self.home_view.selection_changed.connect(self._on_preset_selected)
        self.home_view.duplicate_requested.connect(self._duplicate_configuration)
        self.home_view.delete_requested.connect(self._delete_preset)
        self.home_view.open_folder_requested.connect(self._open_folder)

        self.config_view.save_requested.connect(self._save_preset)
        self.config_view.cancel_requested.connect(self._cancel_editing)
        self.config_view.delete_requested.connect(self._delete_preset)
        self.config_view.dirty_changed.connect(lambda _dirty: self._show_unsaved_note())

        self.calibration_view.back_requested.connect(self._back_to_config)
        self.calibration_view.retry_requested.connect(self._retry_calibration)
        self.calibration_view.start_recording_requested.connect(self._start_recording_after_calibration)

        self.header.pause_button.clicked.connect(self._toggle_pause)
        self.header.stop_button.clicked.connect(self._ask_to_stop)
        self.recording_view.resume_requested.connect(self._resume_recording)
        self.recording_view.marker_clicked.connect(self._on_marker_clicked)
        self.recording_view.note_started.connect(self._on_note_started)
        self.recording_view.note_submitted.connect(self._on_note_submitted)
        self.recording_view.note_cancelled.connect(self._on_note_cancelled)
        self.recording_view.side_panel_toggled.connect(
            lambda visible: self.ui_state.set_flag("recording_side_panel", visible))
        self.recording_view.frame_rate_changed.connect(lambda fps: self.ui_state.set_number("plot_frame_rate", fps))
        self.recording_view.grid_toggled.connect(lambda shown: self.ui_state.set_flag("plot_grid", shown))
        self.recording_view.view_changed.connect(lambda view: self.ui_state.set_text("plot_view", view))

    def _spawn(self, coro) -> asyncio.Task:
        """Create a fire-and-forget task whose exceptions are logged.

        Without this, an unhandled exception in a never-awaited task is lost
        (or only warned about at GC time). Logging at ERROR also routes the
        failure to a user popup via the GUI log handler.
        """

        task = asyncio.create_task(coro)

        def _done(t: asyncio.Task) -> None:
            try:
                t.result()
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Unhandled exception in GUI task")

        task.add_done_callback(_done)
        return task

    def _wire_bridge_signals(self) -> None:
        self.bridge.state_changed.connect(self._on_state_changed)
        self.bridge.progress.connect(self._on_progress)
        self.bridge.error.connect(self._on_error)
        self.bridge.device_stalled.connect(self._on_device_stalled)
        self.bridge.device_recovered.connect(self._on_device_recovered)
        self.bridge.restore_failed.connect(self._on_restore_failed)
        self.bridge.restore_succeeded.connect(self._on_restore_succeeded)
        self.bridge.preview_samples.connect(self._on_preview_samples)
        self.bridge.device_notice.connect(self._on_device_notice)
        self.bridge.device_marker.connect(self._on_device_marker)
        self.bridge.stream_rate.connect(self._on_stream_rate)
        self.bridge.restore_attempt.connect(self._on_restore_attempt)

    def _load_plugins(self) -> None:
        plugins = self.plugins_manager.get_available_device_plugins()
        self.config_view.set_plugins(plugins)

        # Provide selectable streams and declared settings per plugin class for
        # the config view; the plugins also check their own settings.
        stream_options: dict[str, list[str]] = {}
        config_schemas: dict[str, tuple] = {}
        # How each plugin is presented (icon, description, simulator).
        self.plugin_info: dict[str, dict] = {}
        for plugin in plugins:
            directory_name, class_name = plugin["directory_name"], plugin["class_name"]
            stream_options[class_name] = list(
                self.plugins_manager.available_streams(directory_name, class_name)
            )
            config_schemas[class_name] = self.plugins_manager.config_schema(
                directory_name, class_name
            )
            self.plugin_info[class_name] = self.plugins_manager.plugin_info(directory_name, class_name)
        self.config_view.set_stream_options(stream_options)
        self.config_view.set_config_schemas(config_schemas)
        self.config_view.set_config_validator(self.plugins_manager.validate_config)
        self.config_view.set_plugin_info(self.plugin_info)
        self.home_view.set_plugin_info(stream_options, config_schemas, self.plugin_info)

    def _reload_presets(self, selected_name: str | None = None) -> None:
        """Fill the configurations list; select ``selected_name``, else the last used one."""
        presets = self.preset_store.list_presets()
        names = [preset.name for preset in presets]
        target_name = selected_name if selected_name in names else self.preset_store.get_last_used_name()
        self.home_view.set_presets(presets, selected=target_name)

    def _switch_view(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        self._show_location(index)
        self._show_unsaved_note()
        if index == self.VIEW_HOME:
            self._set_start_button_enabled(True)
            self.home_view.focus_list()

    def _show_unsaved_note(self) -> None:
        """In the editor, the header says when there are unsaved changes."""
        editing = self.stack.currentIndex() == self.VIEW_CONFIG
        self.header.set_note("● Unsaved changes" if editing and self.config_view.has_unsaved_changes() else "")

    def _show_location(self, index: int) -> None:
        """Where the user is, in the header bar."""
        name = self._active_preset.name if self._active_preset else ""
        if index == self.VIEW_HOME:
            self.header.set_location("Configurations")
        elif index == self.VIEW_CONFIG:
            self.header.set_location("Configurations", self.config_view.title())
        elif index == self.VIEW_CALIBRATION:
            self.header.set_location(name, "Calibration")
        else:
            self.header.set_location(name, "Recording")

    def _on_preset_selected(self, name: str) -> None:
        self.preset_store.set_last_used_name(name)

    # ------------------------------------------------------------------
    #  Configurations: list -> editor
    # ------------------------------------------------------------------

    def _preset_names(self) -> list[str]:
        return [preset.name for preset in self.preset_store.list_presets()]

    def _add_configuration(self) -> None:
        self.config_view.edit_preset(RecordingPreset(name=""), None, self._preset_names())
        self._switch_view(self.VIEW_CONFIG)

    def _edit_configuration(self, name: str) -> None:
        preset = self.preset_store.get_preset(name)
        if preset is None:
            return
        self.config_view.edit_preset(preset, preset.name, self._preset_names())
        self._switch_view(self.VIEW_CONFIG)

    def _duplicate_configuration(self, name: str) -> None:
        """Save a copy as "<name> (copy)" (or "(copy 2)", …) and select it."""
        preset = self.preset_store.get_preset(name)
        if preset is None:
            return
        taken = {other.casefold() for other in self._preset_names()}
        copy_name, number = f"{name} (copy)", 2
        while copy_name.casefold() in taken:
            copy_name, number = f"{name} (copy {number})", number + 1
        copy = RecordingPreset.from_dict({**preset.to_dict(), "name": copy_name})
        try:
            self.preset_store.save_preset(copy)
        except PresetStoreError as exc:
            dialogs.inform(self, "Configuration not saved", str(exc), kind="error")
            return
        self.toasts.show_toast(f"Duplicated as {copy_name}", kind="success")
        self.preset_store.set_last_used_name(copy_name)
        self._reload_presets(selected_name=copy_name)

    def _open_folder(self, folder: str) -> None:
        """Open an output directory in the file manager (it exists after the first recording)."""
        path = Path(folder).resolve()
        if not path.is_dir():
            self.toasts.show_toast(
                f"{folder} does not exist yet: the first recording creates it.", kind="info"
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _start_configuration(self, name: str) -> None:
        preset = self.preset_store.get_preset(name)
        if preset is None:
            return
        # The devices as switched on the list's cards for this run; the configuration stays as saved.
        self._run_switches = self.home_view.run_switches(name)
        preset = self.home_view.for_start(preset)
        problem = start_problem(preset, self.plugins_manager.validate_config)
        if problem:
            dialogs.inform(self, *problem)
            return
        self._start_from_config(preset)

    def _save_preset(self, preset: RecordingPreset, original_name: str | None = None) -> None:
        try:
            self.preset_store.save_preset(preset)
            if original_name and original_name.casefold() != preset.name.casefold():
                self.preset_store.delete_preset(original_name)  # renamed
        except PresetStoreError as exc:
            dialogs.inform(self, "Configuration not saved", str(exc), kind="error")
            return
        self.config_view.mark_saved()
        self.toasts.show_toast(f"Saved configuration: {preset.name}", kind="success")
        self.preset_store.set_last_used_name(preset.name)
        self._reload_presets(selected_name=preset.name)
        self._switch_view(self.VIEW_HOME)

    def _cancel_editing(self) -> None:
        """Back to the list; unsaved changes are saved, discarded or kept as the user says."""
        if self.config_view.has_unsaved_changes():
            name = self.config_view.current_preset().name
            answer = dialogs.choose(
                self,
                "Unsaved changes",
                f"Save changes to '{name}'?" if name else "Save the new configuration?",
                [
                    dialogs.Choice("discard", "Discard changes", "danger"),
                    dialogs.Choice("keep", "Keep editing"),
                    dialogs.Choice("save", "Save", "primary"),
                ],
                default="save",
                escape="keep",
            )
            if answer == "save":
                self.config_view._emit_save()  # back to the list once saved
                return
            if answer != "discard":
                return  # stay in the editor
        self._reload_presets()
        self._switch_view(self.VIEW_HOME)

    def _delete_preset(self, name: str) -> None:
        if not dialogs.confirm(
            self,
            "Delete configuration",
            f"Delete the configuration '{name}'? This can't be undone.",
            action="Delete",
            danger=True,
        ):
            return

        try:
            deleted = self.preset_store.delete_preset(name)
        except PresetStoreError as exc:
            dialogs.inform(self, "Configuration not deleted", str(exc), kind="error")
            return
        if deleted:
            self.toasts.show_toast(f"Deleted configuration: {name}", kind="success")
        self._reload_presets()
        self._switch_view(self.VIEW_HOME)

    def _start_from_config(self, preset: RecordingPreset) -> None:
        if self.home_view.busy:
            return

        self._set_start_button_enabled(False)

        devices = [device.device_name for device in preset.devices if device.enabled]
        self._open_progress("start", f"Starting {preset.name}", devices, cancellable=True)

        self._startup_task = self._spawn(self._start_from_config_async(preset))

    def _cancel_startup(self) -> None:
        if self._startup_task is not None and not self._startup_task.done():
            self._startup_task.cancel()

    def _open_progress(self, owner: str, title: str, devices: list[str], *, cancellable: bool) -> None:
        """Show every device's progress for a flow (see SessionProgressPanel)."""
        self._progress_owner = owner
        self.progress_panel.open(title, devices, cancellable=cancellable)
        self.progress_panel.set_state(self.orchestrator.get_state().value if self.orchestrator else "idle")
        self.toasts.raise_()  # notices stay readable and closable

    def _close_progress(self, owner: str) -> None:
        if self._progress_owner != owner:
            return
        self._progress_owner = None
        self.progress_panel.close_panel()

    def _device_icons(self) -> dict[str, str]:
        """Each device of the active configuration -> its plugin's icon."""
        if not self._active_preset:
            return {}
        return {device.device_name: device_icon(self.plugin_info.get(device.class_name, {}).get("icon", ""))
                for device in self._active_preset.devices}

    def _session_devices(self) -> list[str]:
        return [device.device_name for device in self.orchestrator.devices_ctrl.devices] if self.orchestrator else []

    def _close_startup_dialog(self) -> None:
        self._close_progress("start")

    async def _start_from_config_async(self, preset: RecordingPreset) -> None:
        try:
            self._last_error_message = None
            self._active_preset = preset
            self.preset_store.set_last_used_name(preset.name)

            self._stream_signal_names = {}
            self._stream_signal_keys = {}
            # Release the previous session's worker processes / log listener
            # before standing up a new orchestrator. A failed start can leave
            # devices connected: disconnect them first so plugins clean up.
            if self.orchestrator is not None:
                if self.orchestrator.get_state() in (SystemState.CONNECTED, SystemState.ERROR):
                    await self.orchestrator.disconnect_all()
                await self.orchestrator.dispose_async()
            # Each device brings its own health check interval (a device setting).
            self.orchestrator = RecordingOrchestrator(output_dir=preset.output_dir,
                                                      output_format=preset.output_format,
                                                      snirf=preset.hdf5_snirf)
            self.orchestrator.set_callbacks(
                on_state_change=self.bridge.on_state_change,
                on_error=self.bridge.on_error,
                on_progress=self.bridge.on_progress,
                on_device_stalled=self.bridge.on_device_stalled,
                on_device_recovered=self.bridge.on_device_recovered,
                on_restore_failed=self.bridge.on_restore_failed,
                on_restore_succeeded=self.bridge.on_restore_succeeded,
                on_preview_samples=self.bridge.on_preview_samples,
                on_device_notice=self.bridge.on_device_notice,
                on_device_marker=self.bridge.on_device_marker,
                on_stream_rate=self.bridge.on_stream_rate,
                on_restore_attempt=self.bridge.on_restore_attempt,
            )

            add_count = 0
            rejected: list[str] = []
            for device in preset.devices:
                if not device.enabled:
                    continue

                # Build a picklable spec and add it as a process-isolated
                # device; the real plugin is constructed inside a worker
                # process, keeping device driver code out of the GUI process.
                spec = DeviceSpec(
                    directory_name=device.directory_name,
                    class_name=device.class_name,
                    device_name=device.device_name,
                    init_kwargs=dict(device.init_kwargs),
                    enabled_streams=list(device.enabled_streams or []),
                )
                if self.orchestrator.add_device_spec(spec):
                    add_count += 1
                else:
                    rejected.append(device.device_name)

            # Never record a silent subset of the configured devices.
            if rejected:
                self._show_start_failure_dialog(
                    f"Could not add device(s): {', '.join(rejected)}. "
                    "Please fix the configuration and try again."
                )
                return

            if add_count == 0:
                dialogs.inform(self, "No device", "No enabled device could be added.")
                self._close_startup_dialog()
                self._set_start_button_enabled(True)
                return

            connected = await self.orchestrator.connect_all(auto_calibrate=False)
            if not connected:
                self._show_start_failure_dialog(
                    "Could not connect to one or more devices. "
                    "Please fix the configuration or device connection and try again."
                )
                return

            self._refresh_signal_name_cache()

            status = self.orchestrator.get_devices_status()
            pending = list(status.get("calibration_pending", []))
            if pending:
                self._close_startup_dialog()
                ready = [d["name"] for d in status.get("devices", []) if d["name"] not in pending]
                self.calibration_view.set_pending_devices(pending, ready, self._device_icons())
                self._switch_view(self.VIEW_CALIBRATION)
                await self._run_calibration_async()
                return

            await self._start_recording_async()
        except asyncio.CancelledError:
            if self.orchestrator:
                try:
                    if self.orchestrator.get_state() not in (SystemState.IDLE,):
                        await self.orchestrator.disconnect_all()
                except Exception:
                    logger.exception("Cleanup error after startup cancel")
            self._close_startup_dialog()
            self._set_start_button_enabled(True)
        except Exception as e:
            self._last_error_message = str(e)
            await self._release_devices_async()
            self._show_start_failure_dialog(
                "An unexpected error occurred while preparing the recording. "
                "Please fix the issue and try again."
            )

    def _retry_calibration(self) -> None:
        self._spawn(self._run_calibration_async())

    async def _run_calibration_async(self) -> None:
        if not self.orchestrator:
            return

        self._last_error_message = None
        self.calibration_view.set_in_progress(True)
        success = await self.orchestrator.calibrate_all()
        self.calibration_view.set_in_progress(False)

        status = self.orchestrator.get_devices_status()
        results: dict[str, bool] = {}
        reports: dict[str, dict] = {}
        for info in status.get("devices", []):
            name = str(info.get("name", ""))
            if info.get("requires_calibration"):
                results[name] = bool(info.get("is_calibrated"))
            if info.get("calibration_report"):
                reports[name] = info["calibration_report"]

        # A failed device's report summary usually says why (e.g. CortiView's status).
        reasons = {name: str(reports[name].get("summary", "")) for name, ok in results.items()
                   if not ok and name in reports}
        self.calibration_view.set_results(results, reasons)
        self.calibration_view.set_channel_reports(reports)
        if success:
            self.toasts.show_toast("Calibration successful", kind="success")
        else:
            # The devices stay connected: stay here so the results remain
            # visible and Retry Calibration / Back (which disconnects) work.
            self._show_start_failure_dialog(
                "Calibration did not complete successfully. Check the results, then "
                "retry the calibration or go back to the configuration.",
                title="Calibration failed",
                return_to_config=False,
            )

    def _back_to_config(self) -> None:
        """Leave the calibration screen: disconnect the devices, show the configuration."""
        self._open_progress("stop", "Going back", self._session_devices(), cancellable=False)
        self._spawn(self._back_to_config_async())

    async def _back_to_config_async(self) -> None:
        try:
            if self.orchestrator and self.orchestrator.get_state() in (
                SystemState.CONNECTED, SystemState.ERROR
            ):
                await self.orchestrator.disconnect_all()
        finally:
            self._close_stop_dialog()
            self._switch_view(self.VIEW_HOME)  # also re-enables Start

    def _start_recording_after_calibration(self) -> None:
        name = self._active_preset.name if self._active_preset else "the recording"
        self._open_progress("start", f"Starting {name}", self._session_devices(), cancellable=False)
        self._spawn(self._start_recording_async())

    async def _start_recording_async(self) -> None:
        if not self.orchestrator:
            self._close_startup_dialog()
            self._set_start_button_enabled(True)
            return

        self._last_error_message = None
        session_info = (
            {"preset": self._active_preset.name, "experiment": self._active_preset.experiment_path or None}
            if self._active_preset else None
        )
        if session_info is not None and self._run_switches:
            # Devices used (true) or not (false) unlike the saved configuration says
            session_info["devices_switched_for_run"] = dict(self._run_switches)
        # Markers from devices (e.g. sent to CortiView) get the names of the marker buttons.
        marker_names = (
            {marker.number: marker.name for marker in self._active_preset.markers}
            if self._active_preset else None
        )
        started = await self.orchestrator.start_recording(
            session_info=session_info, marker_names=marker_names
        )
        if not started:
            # Back on the configuration screen nothing may hold the devices.
            await self._release_devices_async()
            self._show_start_failure_dialog(
                "Recording did not start correctly. "
                "Please fix the issue and try again."
            )
            return

        self._close_startup_dialog()
        self._refresh_signal_name_cache()
        self._reset_session_view()
        self._configure_recording_view()
        self._switch_view(self.VIEW_RECORDING)
        self._status_timer.start()
        self.toasts.show_toast("Recording started", kind="success")
        self._arm_experiment()

    def _pause_recording(self) -> None:
        self._spawn(self._pause_recording_async())

    async def _pause_recording_async(self) -> None:
        if not self.orchestrator:
            return
        await self.orchestrator.pause_recording()

    def _resume_recording(self) -> None:
        self._spawn(self._resume_recording_async())

    async def _resume_recording_async(self) -> None:
        if not self.orchestrator:
            return
        await self.orchestrator.resume_recording()

    def _stop_recording(self) -> None:
        self._open_progress("stop", "Stopping the recording", self._session_devices(), cancellable=False)
        self._spawn(self._stop_recording_async())

    def _close_stop_dialog(self) -> None:
        self._close_progress("stop")

    async def _stop_recording_async(self) -> None:
        try:
            if not self.orchestrator:
                self._switch_view(self.VIEW_HOME)
                return

            # A running experiment goes on (e.g. to download its results); one
            # still waiting for data is not started any more.
            self._cancel_pending_experiment()
            state = self.orchestrator.get_state()
            if state in (SystemState.RECORDING, SystemState.PAUSED):
                await self.orchestrator.stop_recording()

            state = self.orchestrator.get_state()
            if state in (SystemState.CONNECTED, SystemState.ERROR):
                await self.orchestrator.disconnect_all()

            self._status_timer.stop()
            self._show_session_status(None, [])  # only while recording
            selected_name = self._active_preset.name if self._active_preset else None
            self._reload_presets(selected_name=selected_name)
            self._switch_view(self.VIEW_HOME)
            where = f" Files are in {self._active_preset.output_dir}." if self._active_preset else ""
            self.toasts.show_toast("Recording stopped." + where, kind="info")
        finally:
            self._close_stop_dialog()

    def closeEvent(self, event) -> None:
        """On X click, dispose devices/recording behind a modal popup, then close.

        Disposal is async, so the first close is deferred: we ignore the event,
        show a no-cancel "Closing" popup and run cleanup; the cleanup task then
        calls self.close() again, which this handler lets through.
        """
        if self._cleanup_done:
            self._remember_window()
            self._end_experiment()
            super().closeEvent(event)
            return

        if self._closing:
            # Cleanup already running; ignore repeated X clicks.
            event.ignore()
            return

        if self.orchestrator is None:
            self._remember_window()
            self._end_experiment()
            super().closeEvent(event)
            return

        self._closing = True
        event.ignore()

        self._close_progress("start")  # a start in progress is cancelled by the disposal
        self._open_progress("stop", "Closing", self._session_devices(), cancellable=False)
        self._spawn(self._dispose_and_close_async())

    async def _dispose_and_close_async(self) -> None:
        try:
            if self.orchestrator is not None:
                state = self.orchestrator.get_state()
                if state in (SystemState.RECORDING, SystemState.PAUSED):
                    await self.orchestrator.stop_recording()

                state = self.orchestrator.get_state()
                if state in (SystemState.CONNECTED, SystemState.ERROR):
                    await self.orchestrator.disconnect_all()

                await self.orchestrator.dispose_async()
        except Exception:
            logger.exception("Error disposing orchestrator on close")
        finally:
            self._status_timer.stop()
            self._close_stop_dialog()
            self._cleanup_done = True
            self.close()

    # ------------------------------------------------------------------
    #  Experiment (Session Settings)
    # ------------------------------------------------------------------

    def _arm_experiment(self) -> None:
        """After a start: end the previous experiment, and start this one once every
        recording device's samples are on the plots."""
        self._end_experiment()
        path = self._active_preset.experiment_path if self._active_preset else ""
        if not path or self.orchestrator is None:
            return
        devices = self.orchestrator.get_devices_status().get("devices", [])
        self._experiment_pending = path
        # Devices whose streams are plotted (marker streams only bring markers).
        self._experiment_waiting_for = {
            device["name"]
            for device in devices
            if device.get("is_reading")
            and any(stream.get("kind") != "markers" for stream in device.get("streams", []))
        }
        self._experiment_timer.start(int(self.EXPERIMENT_DATA_TIMEOUT_S * 1000))
        self.toasts.show_toast("The experiment starts when every device shows data.", kind="info")
        self._start_experiment_if_ready()

    def _start_experiment_if_ready(self) -> None:
        if self._experiment_pending and not self._experiment_waiting_for:
            self._launch_experiment()

    @gui_safe
    def _on_experiment_wait_timeout(self) -> None:
        if not self._experiment_pending:
            return
        silent = ", ".join(sorted(self._experiment_waiting_for))
        self._launch_experiment()
        self.toasts.show_toast(
            f"The experiment started although no data has arrived yet from: {silent}.",
            kind="warning", title="Experiment started", sticky=True,
        )

    def _launch_experiment(self) -> None:
        path, self._experiment_pending = self._experiment_pending, None
        self._experiment_waiting_for = set()
        self._experiment_timer.stop()
        try:
            self._experiment.start(path)
        except (OSError, ValueError) as exc:
            logger.error("Could not start the experiment: %s", exc)
            return
        if self.orchestrator is not None:
            # In the markers CSV, on the clock of the samples.
            self.orchestrator.add_marker(
                self._current_timestamp(), "experiment_started", 0, Path(path).parent.name
            )
        self.recording_view.add_recent(f"Experiment started: {Path(path).parent.name}")
        self.toasts.show_toast(f"Experiment started: {Path(path).parent.name}", kind="success")

    def _cancel_pending_experiment(self) -> None:
        self._experiment_pending = None
        self._experiment_waiting_for = set()
        self._experiment_timer.stop()

    def _end_experiment(self) -> None:
        self._cancel_pending_experiment()
        self._experiment.stop()

    def _reset_session_view(self) -> None:
        """A new recording: no recent markers, nothing reconnecting or slow."""
        self.recording_view.clear_recent()
        self._reconnecting.clear()
        self._slow_streams.clear()
        self._rate_meter.reset()
        self._note_time = None
        self._show_reconnecting()

    def _configure_recording_view(self) -> None:
        if not self._active_preset:
            return

        self.recording_view.x_window_spin.setValue(self._active_preset.plot_window_s)
        self.recording_view.set_markers(self._active_preset.markers)

        signal_keys: list[str] = []
        for stream_signal_keys in self._stream_signal_keys.values():
            signal_keys.extend(stream_signal_keys)

        self.recording_view.set_signal_keys(signal_keys)

    def _refresh_signal_name_cache(self) -> None:
        if not self.orchestrator:
            return

        units = {}
        for device in self.orchestrator.devices_ctrl.devices:
            for stream in device.get_streams().values():
                if stream.is_marker_stream:
                    continue  # its markers are drawn as lines, not plotted
                names, details = stream.get_signals_info()
                if names:
                    signal_names = list(names)
                    key = (device.device_name, stream.name)
                    self._stream_signal_names[key] = signal_names
                    self._stream_signal_keys[key] = self._build_signal_keys(
                        device.device_name, stream.name, signal_names
                    )
                    for signal_key, detail in zip(self._stream_signal_keys[key], details):
                        units[signal_key] = signal_unit(detail)
        self.recording_view.plot_panel.set_signal_units(units)

    @gui_safe
    def _refresh_runtime_status(self) -> None:
        if not self.orchestrator:
            return

        stats = self.orchestrator.get_recording_stats()
        self.recording_view.set_recording_stats(stats)

        devices_status = self.orchestrator.get_devices_status()
        health = self.orchestrator.get_health_status()
        self.recording_view.update_device_status(devices_status.get("devices", []), health)
        elapsed = float(stats.get("duration_seconds", 0.0)) if stats.get("is_recording") else None
        devices = devices_status.get("devices", [])
        measured = self._rate_meter.update(devices, time.monotonic())
        attempts = {name: info.get("attempt") for name, info in self._reconnecting.items()}
        health = {
            str(device.get("name", "")): device_health(device, measured, self._slow_streams, attempts)
            for device in devices
        }
        self._show_session_status(elapsed, devices, health)

    def _show_session_status(self, elapsed: float | None, devices: list[dict], health: dict | None = None) -> None:
        """The recording time and one chip per device (health, battery) in the header."""
        self.header.set_elapsed(elapsed)
        self.header.set_devices(devices, health)

    @gui_safe
    def _on_state_changed(self, state: str) -> None:
        self.header.set_state(state)
        self.progress_panel.set_state(state)
        recording = state in (SystemState.RECORDING.value, SystemState.PAUSED.value)
        self.header.set_session_controls(recording, paused=state == SystemState.PAUSED.value)

        if state == SystemState.PAUSED.value:
            self.recording_view.set_pause_state(True)
        elif state == SystemState.RECORDING.value:
            self.recording_view.set_pause_state(False)
        else:
            # Leaving the active recording loop: drop any reconnection banner.
            if self._reconnecting:
                self._reconnecting.clear()
                self._show_reconnecting()

    def _toggle_pause(self) -> None:
        if self.header.state == SystemState.PAUSED.value:
            self._resume_recording()
        else:
            self._pause_recording()

    def _ask_to_stop(self) -> None:
        """Stop asks first: one click must not end a session."""
        if dialogs.confirm(
            self,
            "Stop recording",
            "Stop recording? The files are closed and the devices disconnect.",
            action="Stop",
            danger=True,
        ):
            self._stop_recording()

    @gui_safe
    def _on_progress(self, message: str, details: dict) -> None:
        """A device's step (connecting, started…) goes to the progress panel; the rest is only logged."""
        if details.get("device") and details.get("step"):
            self.progress_panel.device_step(details["device"], details["step"], details.get("status", ""))
            if details["step"] == "calibrate":
                self.calibration_view.device_step(details["device"], details.get("status", ""))
        elif details.get("step") == "output":  # e.g. building the HDF5 file after Stop
            status = details.get("status")
            percent = int(round(100 * float(details.get("fraction") or 0.0)))
            text = {"done": f"{message}: done", "failed": f"{message}: failed (kept as XDF)"}.get(
                status, f"{message}… {percent} %")
            self.progress_panel.set_detail(text)

    @gui_safe
    def _on_error(self, message: str) -> None:
        # Shown with the failure dialog's details; every error is also logged,
        # which opens the error window (_on_log_popup).
        self._last_error_message = message

    @gui_safe
    def _on_log_popup(self, level: str, message: str) -> None:
        """Show ERROR/CRITICAL log records in a single, enumerated popup.

        Rather than stacking a new dialog per error, accumulate outstanding
        errors into one window and refresh it in place. The list resets when the
        user closes the window.
        """
        if not self._error_messages or self._error_messages[-1] != message:
            self._error_messages.append(message)
        if level == "CRITICAL":
            self._error_has_critical = True

        if len(self._error_messages) == 1:
            body = self._error_messages[0]
            title = "Error"
        else:
            body = "\n".join(
                f"{i}. {m}" for i, m in enumerate(self._error_messages, 1)
            )
            title = "Errors"
        kind = "error" if self._error_has_critical else "warning"

        if self._error_dialog is not None:
            self._error_dialog.set_message(title, body, kind)
            self._error_dialog.raise_()
            self._error_dialog.activateWindow()
            return

        dialog = dialogs.MessageDialog(self, title, body, kind=kind)
        # Non-blocking so a reconnection-time popup never freezes the event loop.
        dialog.setModal(False)
        dialog.finished.connect(self._on_error_dialog_closed)
        self._error_dialog = dialog
        dialog.show()

    @gui_safe
    def _on_error_dialog_closed(self, _result: int) -> None:
        """Reset the accumulated error list when the user closes the window."""
        self._error_messages.clear()
        self._error_has_critical = False
        self._error_dialog = None

    async def _release_devices_async(self) -> None:
        """Disconnect devices a failed start left connected, so other apps can use them."""
        if self.orchestrator is None or self.orchestrator.get_state() not in (
            SystemState.CONNECTED, SystemState.ERROR
        ):
            return
        try:
            await self.orchestrator.disconnect_all()
        except Exception:
            logger.exception("Error disconnecting devices after a failed start")

    def _show_start_failure_dialog(
        self,
        reason_hint: str,
        *,
        title: str = "Unable to start recording",
        return_to_config: bool = True,
    ) -> None:
        """Show blocking popup after failed start flow with retry guidance."""
        self._close_startup_dialog()
        dialog = dialogs.MessageDialog(
            self, title, reason_hint.strip(), kind="warning", details=self._last_error_message
        )
        dialog.exec()
        if return_to_config:
            self._switch_view(self.VIEW_HOME)
            self._set_start_button_enabled(True)

    def _set_start_button_enabled(self, enabled: bool) -> None:
        self.home_view.set_busy(not enabled)

    @gui_safe
    def _on_device_stalled(self, device_name: str, stream_name: str) -> None:
        # Connection lost: the banner and the device's chip say so until restore succeeds.
        self._reconnecting.setdefault(device_name, {"attempt": None, "since": time.time()})
        self.recording_view.plot_panel.set_stream_stalled(f"{device_name}:{stream_name}", True)
        self._show_reconnecting()
        self._refresh_runtime_status()

    @gui_safe
    def _on_device_recovered(self, device_name: str, stream_name: str) -> None:
        self.recording_view.plot_panel.set_stream_stalled(f"{device_name}:{stream_name}", False)
        self.toasts.show_toast(f"{device_name} ({stream_name}) sends data again.", kind="success")
        self._refresh_runtime_status()

    @gui_safe
    def _on_restore_failed(self, device_name: str) -> None:
        # Error text is surfaced via the ERROR log popup; the banner is already
        # shown from the stall. Keep the device marked as reconnecting.
        self._reconnecting.setdefault(device_name, {"attempt": None, "since": time.time()})
        self._show_reconnecting()

    @gui_safe
    def _on_restore_succeeded(self, device_name: str) -> None:
        # Restore confirmed: hide the reconnection banner for this device.
        self._reconnecting.pop(device_name, None)
        self._show_reconnecting()
        self._refresh_runtime_status()

    @gui_safe
    def _on_restore_attempt(self, device_name: str, attempt: int, outcome: str) -> None:
        entry = self._reconnecting.setdefault(device_name, {"attempt": None, "since": time.time()})
        entry["attempt"] = attempt
        self._show_reconnecting()
        self._refresh_runtime_status()

    @gui_safe
    def _on_stream_rate(self, device_name: str, stream_name: str, percent: int, low: bool) -> None:
        """A stream became slow (amber chip and a toast) or is back to its rate."""
        key = (device_name, stream_name)
        if low:
            if key not in self._slow_streams:
                self.toasts.show_toast(
                    f"{device_name} {stream_name} is slow: {percent} % of its sampling rate. Recording goes on.",
                    kind="warning",
                )
            self._slow_streams[key] = percent
        else:
            self._slow_streams.pop(key, None)
        self._refresh_runtime_status()

    def _show_reconnecting(self) -> None:
        """The recording screen's banner: who is reconnecting, which attempt, since when."""
        entries = [
            (name, info.get("attempt"), time.strftime("%H:%M:%S", time.localtime(info["since"])))
            for name, info in sorted(self._reconnecting.items())
        ]
        others = set(self._session_devices()) - set(self._reconnecting)
        self.recording_view.show_reconnecting(entries, others_recording=bool(others))

    @gui_safe
    def _on_device_notice(self, device_name: str, message: str) -> None:
        """Show a device's message until the user closes it, without blocking the session."""
        self.toasts.show_toast(message, kind="info", title=device_name, sticky=True)

    @gui_safe
    def _on_device_marker(self, device_name: str, stream_name: str, timestamp: float, number: int, name: str) -> None:
        """Draw a device's marker like a marker button's (already saved by the backend)."""
        # Same line as _on_marker_clicked; the plots run on wall-clock time.
        wall_time = timestamp + (time.time() - shared_clock.now())
        self.recording_view.plot_panel.add_marker_line(wall_time, str(number))
        self.recording_view.add_recent(f"{number}  {name} · {device_name}", wall_time)

    def _current_timestamp(self) -> float:
        # The clock of the recorded samples and of the automatic session events.
        return shared_clock.now()

    @gui_safe
    def _on_marker_clicked(self, number: int) -> None:
        if not self.orchestrator:
            return
        ts = self._current_timestamp()
        name = str(number)
        if self._active_preset:
            for m in self._active_preset.markers:
                if m.number == number:
                    name = m.name
                    break
        self.orchestrator.add_marker(ts, "marker", number, name)
        # The plot panel rebases all sample timestamps to wall-clock (time.time()),
        # so the visual line must be positioned in that domain — not the LSL clock.
        wall_ts = time.time()
        self.recording_view.plot_panel.add_marker_line(wall_ts, str(number))
        self.recording_view.add_recent(f"{number}  {name}", wall_ts)

    def _on_note_started(self) -> None:
        # The note gets the time the user started typing it, not when Enter was pressed.
        self._note_time = (self._current_timestamp(), time.time())

    def _on_note_cancelled(self) -> None:
        self._note_time = None

    @gui_safe
    def _on_note_submitted(self, text: str) -> None:
        if not self.orchestrator:
            return
        ts, wall_ts = self._note_time or (self._current_timestamp(), time.time())
        self._note_time = None
        self.orchestrator.add_marker(ts, "note", 0, text)
        self.recording_view.plot_panel.add_marker_line(wall_ts, "N")
        self.recording_view.add_recent(f"Note: {text}", wall_ts)

    @gui_safe
    def _on_preview_samples(self, device_name: str, stream_name: str, rows) -> None:
        """A batch of a stream's rows ``[timestamp, *values]`` (an array, or lists if ragged)."""
        key = (device_name, stream_name)
        signal_names = self._stream_signal_names.get(key)
        if not signal_names and len(rows):
            value_count = max(0, len(rows[0]) - 1)
            signal_names = [f"ch_{idx}" for idx in range(value_count)]
            self._stream_signal_names[key] = signal_names
            self._stream_signal_keys[key] = self._build_signal_keys(
                device_name, stream_name, signal_names
            )
            self._configure_recording_view()

        signal_keys = self._stream_signal_keys.get(key)
        if not signal_names or not signal_keys:
            return

        self.recording_view.ingest_device_rows(rows, signal_keys)
        if len(rows) and device_name in self._experiment_waiting_for:
            self._experiment_waiting_for.discard(device_name)  # its samples are on the plots
            self._start_experiment_if_ready()

    def _build_signal_keys(self, device_name: str, stream_name: str, signal_names: list[str]) -> list[str]:
        return [f"{device_name}:{stream_name}:{signal_name}" for signal_name in signal_names]


def signal_unit(detail) -> str:
    """A channel's unit from the plugin's details (a dict or a dataclass with ``unit``), or ""."""
    unit = detail.get("unit") if isinstance(detail, dict) else getattr(detail, "unit", "")
    return str(unit) if isinstance(unit, str) else ""
