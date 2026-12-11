"""Settings shared by the Spectrum C23 plugins (see ``config_schema``)."""

from pathlib import Path

from ..config_schema import ConfigField

TEMPLATE_PATH = "./assets/plugins/devices/spectrum_c23/example_template_new.template"

SIGNAL_FILTER_FIELDS = (
    ConfigField("read_raw_signals", True, help="Record the 760/850 nm light intensity channels"),
    ConfigField("read_haemo_signals", True, help="Record the HbO/HbR channels"),
)


def signal_filter_problems(config: dict) -> list[str]:
    """At least one of the two signal filters must be on (wrong types are reported by the base check)."""
    if (config.get("read_raw_signals", True) is False
            and config.get("read_haemo_signals", True) is False):
        return ["At least one of read_raw_signals and read_haemo_signals must be on"]
    return []


def template_problems(config: dict) -> list[str]:
    """The template file must exist (relative paths resolve against the working directory)."""
    template_path = config.get("template_path", TEMPLATE_PATH)
    if isinstance(template_path, str) and not Path(template_path).is_file():
        return [f"Template file not found: {template_path}"]
    return []
