"""Battery levels of the recording devices, as shown in the header's device chips."""

LOW_PERCENT = 30
CRITICAL_PERCENT = 15


def _duration(minutes: int) -> str:
    hours, rest = divmod(int(minutes), 60)
    return f"{hours} h {rest} min" if hours else f"{rest} min"


def battery_state(percent: float) -> str:
    """The theme state of a level: ``"error"`` below CRITICAL_PERCENT, ``"warn"`` below LOW_PERCENT, else ``""``."""
    if percent < CRITICAL_PERCENT:
        return "error"
    if percent < LOW_PERCENT:
        return "warn"
    return ""


def battery_icon(battery: dict) -> str:
    """The name of the icon for a battery report (``BaseDevice.get_battery()``)."""
    if battery.get("charging"):
        return "battery-charging"
    percent = battery["percent"]
    if percent < LOW_PERCENT:
        return "battery-low"
    if percent < 70:
        return "battery-medium"
    return "battery-full"


def battery_text(battery: dict) -> str:
    return f"{round(battery['percent'])} %"


def battery_tooltip(name: str, battery: dict) -> str:
    """One line: level, charging or the time left, and a warning when low."""
    percent = round(battery["percent"])
    tip = f"{name}: {percent} %"
    if battery.get("charging"):
        tip += ", charging"
        if "minutes_to_full" in battery:
            tip += f", full in {_duration(battery['minutes_to_full'])}"
    elif "minutes_left" in battery:
        tip += f", about {_duration(battery['minutes_left'])} of operation left"
    if percent < CRITICAL_PERCENT:
        tip += " (very low)"
    elif percent < LOW_PERCENT:
        tip += " (low)"
    return tip
