"""Checks a configuration (preset) before it starts, and describes its devices' streams."""

from typing import Any, Callable, Iterable

from src.gui.models.presets import DevicePreset, RecordingPreset
from src.gui.services.experiment_launcher import launcher_problem
from src.naming import name_problem
from src.plugins.devices.config_schema import ConfigField

# (directory_name, class_name, settings) -> problems; see PluginsManager.validate_config.
SettingsProblems = Callable[[str, str, dict[str, Any]], list[str]]


def device_streams(device: DevicePreset, available: list[str], schema: Iterable[ConfigField] = ()) -> list[str]:
    """The streams a device row records.

    Its ticked streams; none stored means all the plugin offers. Plugins whose
    streams come from a table setting (each row one stream, e.g. DT9800 channels)
    list the names configured there.
    """
    if device.enabled_streams:
        return list(device.enabled_streams)
    if available:
        return list(available)
    names: list[str] = []
    for setting in schema:
        rows = device.init_kwargs.get(setting.key) if setting.stream_name_column else None
        if isinstance(rows, list):
            names.extend(str(row.get(setting.stream_name_column, "?")) for row in rows if isinstance(row, dict))
    return names


def start_problem(preset: RecordingPreset, settings_problems: SettingsProblems | None) -> tuple[str, str] | None:
    """``(title, message)`` of the first reason ``preset`` can't start, or None."""
    devices = list(enumerate(preset.devices, start=1))
    enabled = [(idx, device) for idx, device in devices if device.enabled]
    if not enabled:
        return "No device", "Switch on at least one device before starting."

    # Device names are part of the recording file names: they must be valid
    # and unique ignoring case (Windows file names are case-insensitive).
    rows_by_name: dict[str, tuple[int, str]] = {}
    for idx, device in enabled:
        problem = name_problem(device.device_name)
        if problem:
            return "Invalid device name", f"Device row {idx}: the name '{device.device_name}' {problem}."
        other_idx, other_name = rows_by_name.setdefault(device.device_name.casefold(), (idx, device.device_name))
        if other_idx != idx:
            return "Duplicate device name", (
                f"Device rows {other_idx} ('{other_name}') and {idx} ('{device.device_name}') have the "
                "same name (ignoring case). Give each device its own name: it is part of the "
                "recording file names."
            )

    # Each plugin checks its own settings (types and device rules), so a wrong
    # value is reported here instead of failing in the device worker.
    if settings_problems is not None:
        for idx, device in enabled:
            problems = list(settings_problems(device.directory_name, device.class_name, dict(device.init_kwargs)))
            if problems:
                return "Invalid device settings", (
                    f"Device row {idx} ({device.device_name}):\n"
                    + "\n".join(f"• {problem}" for problem in problems)
                    + "\n\nEdit the configuration and fix them in the row's Configure popup."
                )

    if preset.experiment_path:
        problem = launcher_problem(preset.experiment_path)
        if problem:
            return "Experiment not found", (
                f"The experiment can't be started: {problem}.\n\n"
                "Edit the configuration: choose its start.bat in Session Settings, or click None."
            )
    # Streams need no check: the Configure popup keeps at least one ticked, and
    # none stored means all of them (see device_streams).
    return None
