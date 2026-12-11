"""Settings the app handles for every device, next to the plugin's own.

They are shown in each device's Configure popup after the plugin's settings
(``PluginsManager.config_schema``) and saved with them (``DevicePreset.init_kwargs``
/ ``DeviceSpec.init_kwargs``), but they are not constructor arguments: ``split``
takes them out before a plugin is built and ``apply`` sets them on the device.
Plugins must not declare constructor arguments with these names.
"""

import logging

from src.plugins.devices.base_device import BaseDevice
from src.plugins.devices.config_schema import ConfigField

logger = logging.getLogger(__name__)

HEALTH_CHECK_INTERVAL_S = "health_check_interval_s"
DEFAULT_HEALTH_CHECK_INTERVAL_S = 3.0

COMMON_SETTINGS: tuple[ConfigField, ...] = (
    ConfigField(
        HEALTH_CHECK_INTERVAL_S,
        DEFAULT_HEALTH_CHECK_INTERVAL_S,
        label="Health check interval [s]",
        help=(
            "A stream that sends no samples for this long is reported stalled and its "
            "device is reconnected. Slow streams always get at least 3 sample periods."
        ),
    ),
)
KEYS = frozenset(setting.key for setting in COMMON_SETTINGS)


def split(config: dict) -> tuple[dict, dict]:
    """``(common settings, plugin constructor kwargs)`` of a device's settings."""
    common = {key: value for key, value in config.items() if key in KEYS}
    plugin = {key: value for key, value in config.items() if key not in KEYS}
    return common, plugin


def problems(config: dict) -> list[str]:
    """What is wrong with the common settings in ``config`` (other keys are ignored)."""
    found: list[str] = []
    for setting in COMMON_SETTINGS:
        if setting.key in config:
            problem = setting.type_problem(config[setting.key])
            if problem:
                found.append(problem)
    interval = config.get(HEALTH_CHECK_INTERVAL_S)
    if isinstance(interval, (int, float)) and not isinstance(interval, bool) and interval <= 0:
        found.append("Health check interval must be greater than 0 s")
    return found


def apply(device: BaseDevice, config: dict) -> None:
    """Set the common settings found in ``config`` on ``device`` (missing: app default)."""
    interval = config.get(HEALTH_CHECK_INTERVAL_S)
    device.health_check_interval_s = None
    if interval is None:
        return
    if problems({HEALTH_CHECK_INTERVAL_S: interval}):
        logger.warning(
            "[%s] ignoring invalid health check interval %r", device.device_name, interval
        )
        return
    device.health_check_interval_s = float(interval)
