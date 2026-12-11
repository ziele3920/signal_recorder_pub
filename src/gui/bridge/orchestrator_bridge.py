from PyQt6.QtCore import QObject, pyqtSignal


class OrchestratorBridge(QObject):
    """Thread-safe bridge from backend callbacks to Qt signals."""

    state_changed = pyqtSignal(str)
    progress = pyqtSignal(str, dict)
    error = pyqtSignal(str)
    device_stalled = pyqtSignal(str, str)
    device_recovered = pyqtSignal(str, str)
    restore_failed = pyqtSignal(str)
    restore_succeeded = pyqtSignal(str)
    preview_samples = pyqtSignal(str, str, object)  # rows: a 2-D array (or lists if ragged)
    device_notice = pyqtSignal(str, str)
    device_marker = pyqtSignal(str, str, float, int, str)
    stream_rate = pyqtSignal(str, str, int, bool)
    restore_attempt = pyqtSignal(str, int, str)

    def on_state_change(self, state) -> None:
        state_value = getattr(state, "value", str(state))
        self.state_changed.emit(str(state_value))

    def on_progress(self, message: str, details: dict) -> None:
        self.progress.emit(message, details)

    def on_error(self, message: str) -> None:
        self.error.emit(message)

    def on_device_stalled(self, device_name: str, stream_name: str) -> None:
        self.device_stalled.emit(device_name, stream_name)

    def on_device_recovered(self, device_name: str, stream_name: str) -> None:
        self.device_recovered.emit(device_name, stream_name)

    def on_restore_failed(self, device_name: str) -> None:
        self.restore_failed.emit(device_name)

    def on_restore_succeeded(self, device_name: str) -> None:
        self.restore_succeeded.emit(device_name)

    def on_preview_samples(self, device_name: str, stream_name: str, rows) -> None:
        self.preview_samples.emit(device_name, stream_name, rows)

    def on_device_notice(self, device_name: str, message: str) -> None:
        self.device_notice.emit(device_name, message)

    def on_device_marker(self, device_name: str, stream_name: str, timestamp: float, number: int, name: str) -> None:
        self.device_marker.emit(device_name, stream_name, float(timestamp), int(number), name)

    def on_stream_rate(self, device_name: str, stream_name: str, percent: int, low: bool) -> None:
        self.stream_rate.emit(device_name, stream_name, int(percent), bool(low))

    def on_restore_attempt(self, device_name: str, attempt: int, outcome: str) -> None:
        self.restore_attempt.emit(device_name, int(attempt), str(outcome))
