"""The bar across the top of the main window.

Left: the app and where you are (``set_location``), and a short note (e.g.
unsaved changes). Right, during a session: one chip per device with its health
and battery (``set_devices``); always: the session state as a coloured pill
(``set_state``; REC pulses); while recording, the elapsed time (``set_elapsed``)
and the large Pause/Resume and Stop buttons (``set_session_controls``).
"""
from __future__ import annotations

from PyQt6.QtCore import QSize, Qt, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget

from src.gui.services.device_health import OK, RECONNECTING, SLOW, DeviceHealth
from src.gui.widgets.battery_status import battery_icon, battery_state, battery_text, battery_tooltip
from src.ui_common import theme
from src.ui_common.icons import icon, set_icon

# SystemState value -> (pill text, theme state). Busy states are shown in the accent colour.
STATE_LOOK = {
    "idle": ("Idle", ""),
    "connecting": ("Connecting", "busy"),
    "connected": ("Connected", ""),
    "calibrating": ("Calibrating", "busy"),
    "starting": ("Starting", "busy"),
    "recording": ("● REC", "rec"),
    "paused": ("❚❚ Paused", "warn"),
    "stopping": ("Stopping", "busy"),
    "disconnecting": ("Disconnecting", "busy"),
    "error": ("Error", "error"),
}
PULSE_MS = 700
HEALTH_STATE = {OK: "ok", SLOW: "warn", RECONNECTING: "error"}  # chip dot -> theme state


def format_elapsed(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _icon_label(name: str, size: int = 14, color: str | None = None) -> QLabel:
    label = QLabel()
    label.setPixmap(icon(name, color).pixmap(QSize(size, size)))
    label.setFixedSize(size, size)
    return label


class DeviceChip(QFrame):
    """A device: whether its data flows (dot and words), and its battery when it reports one."""

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.setProperty("role", "chip")
        self.setFixedHeight(26)
        self.name = name
        self.health = DeviceHealth(OK)
        self._battery: dict | None = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 3, 10, 3)
        layout.setSpacing(6)
        self.status_dot = theme.label("", "dot")
        self.status_dot.setFixedSize(8, 8)
        self.name_label = QLabel(name)
        self.status_label = theme.label("", "chip-status")
        self.status_label.hide()
        self.battery_icon = QLabel()
        self.battery_icon.setFixedSize(16, 16)
        self.battery_label = theme.tabular(QLabel())
        for widget in (self.status_dot, self.name_label, self.status_label, self.battery_icon, self.battery_label):
            layout.addWidget(widget)
        self.set_health(self.health)

    def set_health(self, health: DeviceHealth) -> None:
        self.health = health
        state = HEALTH_STATE.get(health.state, "ok")
        theme.set_role(self.status_dot, "dot", state=state)
        self.status_label.setText(health.text)
        self.status_label.setVisible(bool(health.text))
        theme.set_role(self.status_label, "chip-status", state=state)
        self.setProperty("health", health.state)
        theme.set_role(self, "chip")
        self._update_tooltip()

    def set_battery(self, battery: dict | None) -> None:
        self._battery = battery or None
        shown = bool(battery)
        self.battery_icon.setVisible(shown)
        self.battery_label.setVisible(shown)
        if shown:
            state = battery_state(battery["percent"])
            color = {"error": theme.TOKENS.err, "warn": theme.TOKENS.warn}.get(state, theme.TOKENS.muted)
            self.battery_icon.setPixmap(icon(battery_icon(battery), color).pixmap(QSize(16, 16)))
            self.battery_label.setText(battery_text(battery))
            theme.set_role(self.battery_label, "" if state else "muted", state=state)
        self._update_tooltip()

    def _update_tooltip(self) -> None:
        lines = [self.name if not self.health.text else f"{self.name}: {self.health.text}"]
        lines += self.health.rates
        if self._battery:
            lines.append(battery_tooltip("Battery", self._battery))
        self.setToolTip("\n".join(lines))


class HeaderBar(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("headerBar")
        self.setFixedHeight(52)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 0, 14, 0)
        layout.setSpacing(10)

        logo = QLabel()
        logo.setPixmap(QIcon(str(theme.APP_ICON)).pixmap(QSize(22, 22)))
        layout.addWidget(logo)
        layout.addWidget(theme.label("Signal Recorder", "app-name"))

        self._location = QWidget()
        self._location_layout = QHBoxLayout(self._location)
        self._location_layout.setContentsMargins(0, 0, 0, 0)
        self._location_layout.setSpacing(6)
        layout.addWidget(self._location)
        self.note_label = theme.label("", "note")  # e.g. "● Unsaved changes" in the editor
        self.note_label.hide()
        layout.addWidget(self.note_label)
        layout.addStretch(1)

        self._chips_box = QWidget()
        self._chips_layout = QHBoxLayout(self._chips_box)
        self._chips_layout.setContentsMargins(0, 0, 0, 0)
        self._chips_layout.setSpacing(6)
        layout.addWidget(self._chips_box, alignment=Qt.AlignmentFlag.AlignVCenter)
        self.chips: dict[str, DeviceChip] = {}

        self.state_pill = theme.label("", "pill")
        self.state_pill.setFixedHeight(22)
        layout.addWidget(self.state_pill, alignment=Qt.AlignmentFlag.AlignVCenter)

        self.elapsed_label = theme.tabular(theme.label("", "elapsed"))
        self.elapsed_label.setToolTip("Recording time")
        self.elapsed_label.hide()
        layout.addWidget(self.elapsed_label)

        self.pause_button = QPushButton("Pause")
        self.pause_button.setProperty("large", True)
        set_icon(self.pause_button, "pause")
        self.pause_button.setToolTip("Pause saving (the plots go on); Resume continues the same files")
        self.stop_button = QPushButton("Stop")
        self.stop_button.setProperty("role", "danger")
        self.stop_button.setProperty("large", True)
        set_icon(self.stop_button, "square")
        self.stop_button.setToolTip("Stop the recording (asks first)")
        for button in (self.pause_button, self.stop_button):
            button.hide()
            layout.addWidget(button)

        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(PULSE_MS)
        self._pulse_timer.timeout.connect(self._pulse)
        self._pulse_on = True
        self.set_state("idle")

    # -- where you are --------------------------------------------------
    def set_location(self, *parts: str) -> None:
        """E.g. ``("Configurations", "Edit configuration")``; the last part is where you are."""
        while self._location_layout.count():
            item = self._location_layout.takeAt(0)
            if item.widget():
                item.widget().hide()  # gone now, deleted later
                item.widget().deleteLater()
        for index, part in enumerate(parts):
            self._location_layout.addWidget(_icon_label("chevron-right", 14, theme.TOKENS.muted))
            last = index == len(parts) - 1
            self._location_layout.addWidget(theme.label(part, "crumb-current" if last else "crumb"))
        self._parts = parts

    def location(self) -> tuple[str, ...]:
        return tuple(getattr(self, "_parts", ()))

    def set_note(self, text: str) -> None:
        """A short note after the location (amber), e.g. unsaved changes; ``""`` hides it."""
        self.note_label.setText(text)
        self.note_label.setVisible(bool(text))

    # -- session ----------------------------------------------------------
    def set_state(self, state: str) -> None:
        text, look = STATE_LOOK.get(state, (state.capitalize(), ""))
        self.state_pill.setText(text)
        self.state_pill.setToolTip(f"Session state: {state}")
        theme.set_role(self.state_pill, state=look)
        self.state = state
        self._pulse_on = True
        if state == "recording":
            self._pulse_timer.start()
        else:
            self._pulse_timer.stop()

    def _pulse(self) -> None:
        """REC fades in and out while recording."""
        self._pulse_on = not self._pulse_on
        theme.set_role(self.state_pill, state="rec" if self._pulse_on else "rec-dim")

    def set_session_controls(self, visible: bool, paused: bool = False) -> None:
        """Pause (or Resume when paused) and Stop, while a recording runs."""
        self.pause_button.setVisible(visible)
        self.stop_button.setVisible(visible)
        self.pause_button.setText("Resume" if paused else "Pause")
        self.pause_button.setProperty("role", "primary" if paused else "")
        set_icon(self.pause_button, "play" if paused else "pause")  # in the colour of the role
        theme.set_role(self.pause_button)

    def set_elapsed(self, seconds: float | None) -> None:
        """The recording time, or None to hide it."""
        self.elapsed_label.setVisible(seconds is not None)
        if seconds is not None:
            self.elapsed_label.setText(format_elapsed(seconds))

    def set_devices(self, devices: list[dict], health: dict[str, DeviceHealth] | None = None) -> None:
        """One chip per device (``get_devices_status()["devices"]``) with its health; ``[]`` removes them."""
        health = health or {}
        names = [str(device.get("name", "")) for device in devices]
        for name in list(self.chips):
            if name not in names:
                self.chips.pop(name).deleteLater()
        for device, name in zip(devices, names):
            chip = self.chips.get(name)
            if chip is None:
                chip = DeviceChip(name)
                self.chips[name] = chip
                self._chips_layout.addWidget(chip)
            chip.set_health(health.get(name, DeviceHealth(OK)))
            chip.set_battery(device.get("battery"))
        self._chips_box.setVisible(bool(self.chips))
