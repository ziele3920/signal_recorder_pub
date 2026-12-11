from dataclasses import dataclass, field
from typing import Any

_DEFAULT_MARKERS = [{"number": i, "name": str(i)} for i in range(1, 6)]

# Presets written before M9 had one health check interval for the whole
# session; it is now a setting of each device (src/backend/device_settings.py).
_LEGACY_HEALTH_KEY = "health_check_interval_s"

# How a recording is stored: key -> (name, explanation for the editor). The recorder's writers
# (src/backend/session_writers.py) know the same keys.
OUTPUT_FORMATS = {
    "csv": ("CSV files", "One CSV file per stream, plus a markers CSV, the session file (JSON) and "
                         "calibration files. Opens in any spreadsheet or script."),
    "xdf": ("XDF file", "One .xdf file with every stream (32-bit values, 64-bit time stamps), the markers "
                        "and events, the session details and calibration files: Lab Streaming Layer's "
                        "format (as LabRecorder writes), read by pyxdf, MATLAB load_xdf, EEGLAB and MNE."),
    "hdf5": ("HDF5 file", "Recorded as an XDF file while the session runs (nothing is lost if the PC stops). "
                          "When Stop is clicked, one .h5 file is built from it (the streams, markers and events, "
                          "the session details and calibration files; read by h5py, MATLAB h5read, HDFView), "
                          "checked, and the .xdf is deleted. If building fails, the .xdf is kept "
                          "(python -m src.recording_io.hdf5 FILE.xdf builds it later)."),
}
DEFAULT_OUTPUT_FORMAT = "csv"
SNIRF_HELP = ("Add a SNIRF group: the .h5 also becomes a SNIRF file for each fNIRS device that describes its "
              "probe (sources, detectors, positions): light intensities, HbO/HbR if recorded, probe positions and "
              "markers, for Homer3, MNE (read_raw_snirf) and NIRS Toolbox, which open it under a .snirf name "
              "(a copy, or renamed). The light intensities are then in the file twice.")


@dataclass
class MarkerConfig:
    """A single numbered marker with a display name."""

    number: int
    name: str

    def to_dict(self) -> dict[str, Any]:
        return {"number": self.number, "name": self.name}

    @staticmethod
    def from_dict(data: dict[str, Any]) -> "MarkerConfig":
        return MarkerConfig(number=int(data["number"]), name=str(data["name"]))


def _default_markers() -> list[MarkerConfig]:
    return [MarkerConfig(number=i, name=str(i)) for i in range(1, 6)]


@dataclass
class DevicePreset:
    """Serializable device configuration for a recording preset."""

    directory_name: str
    class_name: str
    device_name: str
    init_kwargs: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    # Enabled stream names for this device (e.g. ["EEG", "ACCGYRO"]).
    enabled_streams: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "directory_name": self.directory_name,
            "class_name": self.class_name,
            "device_name": self.device_name,
            "init_kwargs": dict(self.init_kwargs),
            "enabled": bool(self.enabled),
            "enabled_streams": list(self.enabled_streams),
        }

    @staticmethod
    def from_dict(data: dict[str, Any]) -> "DevicePreset":
        return DevicePreset(
            directory_name=str(data.get("directory_name", "")).strip(),
            class_name=str(data.get("class_name", "")).strip(),
            device_name=str(data.get("device_name", "")).strip() or "UnnamedDevice",
            init_kwargs=dict(data.get("init_kwargs", {})),
            enabled=bool(data.get("enabled", True)),
            enabled_streams=[str(s).strip() for s in data.get("enabled_streams", []) if str(s).strip()],
        )


@dataclass
class RecordingPreset:
    """Serializable full recording session preset."""

    name: str
    output_dir: str = "./recordings"
    plot_window_s: float = 20.0
    plot_update_interval_ms: int = 500
    devices: list[DevicePreset] = field(default_factory=list)
    markers: list[MarkerConfig] = field(default_factory=_default_markers)
    # Launcher (e.g. start.bat) of an experiment started once every device shows
    # data; empty: none.
    experiment_path: str = ""
    # How recordings are stored (a key of OUTPUT_FORMATS); HDF5 only: add a SNIRF group for fNIRS devices.
    output_format: str = DEFAULT_OUTPUT_FORMAT
    hdf5_snirf: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "output_dir": self.output_dir,
            "plot_window_s": float(self.plot_window_s),
            "plot_update_interval_ms": int(self.plot_update_interval_ms),
            "devices": [device.to_dict() for device in self.devices],
            "markers": [m.to_dict() for m in self.markers],
            "experiment_path": self.experiment_path,
            "output_format": self.output_format,
            "hdf5_snirf": bool(self.hdf5_snirf),
        }

    @staticmethod
    def from_dict(data: dict[str, Any]) -> "RecordingPreset":
        devices = [
            DevicePreset.from_dict(raw)
            for raw in data.get("devices", [])
            if isinstance(raw, dict)
        ]
        legacy_interval = data.get(_LEGACY_HEALTH_KEY)
        if legacy_interval is not None:
            # Old format: the session's interval becomes each device's own.
            legacy_interval = float(legacy_interval)
            for device in devices:
                device.init_kwargs.setdefault(_LEGACY_HEALTH_KEY, legacy_interval)
        raw_markers = data.get("markers")
        if raw_markers and isinstance(raw_markers, list):
            markers = [MarkerConfig.from_dict(m) for m in raw_markers if isinstance(m, dict)]
        else:
            markers = _default_markers()
        return RecordingPreset(
            name=str(data.get("name", "UnnamedPreset")).strip() or "UnnamedPreset",
            output_dir=str(data.get("output_dir", "./recordings")),
            plot_window_s=float(data.get("plot_window_s", 20.0)),
            plot_update_interval_ms=int(data.get("plot_update_interval_ms", 500)),
            devices=devices,
            markers=markers,
            experiment_path=str(data.get("experiment_path") or "").strip(),
            output_format=(data.get("output_format") if data.get("output_format") in OUTPUT_FORMATS
                           else DEFAULT_OUTPUT_FORMAT),
            hdf5_snirf=data.get("hdf5_snirf") is True,
        )


def default_simulator_preset() -> RecordingPreset:
    """Default preset for first app run."""

    return RecordingPreset(
        name="Simulator",
        output_dir="./recordings",
        plot_window_s=20.0,
        plot_update_interval_ms=500,
        devices=[
            DevicePreset(
                directory_name="spectrum_c23",
                class_name="SpectrumC23Sim",
                device_name="SpectrumC23Sim",
                init_kwargs={
                    "sampling_rate": 35.0,
                    "read_raw_signals": True,
                    "read_haemo_signals": True,
                    "health_check_interval_s": 3.0,
                },
                enabled=True,
                enabled_streams=["DATA"],
            )
        ],
    )
