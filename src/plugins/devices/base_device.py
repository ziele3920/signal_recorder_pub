from abc import ABC, abstractmethod
from dataclasses import dataclass
from queue import Queue
from threading import Lock
from typing import ClassVar, Iterable, Optional

import numpy as np

from src.naming import name_problem

from .config_schema import ConfigField


@dataclass(frozen=True, eq=False)
class SampleBlock:
    """Many consecutive samples of one stream, as arrays.

    ``timestamps`` has shape (n,), ``values`` (n, channels), both float64. A
    stream queue carries either single samples ``{"timestamp": t, "data":
    [...]}`` or blocks; blocks avoid one queue item (and one pickle across the
    worker boundary) per sample, which matters at kHz rates.
    """

    timestamps: np.ndarray
    values: np.ndarray

    @classmethod
    def of(cls, timestamps, values) -> "SampleBlock":
        """Build a block; ``values`` may be (n,) for a single channel.

        Raises:
            ValueError: If the shapes don't match or the data isn't numeric.
        """
        stamps = np.asarray(timestamps, dtype=np.float64).reshape(-1)
        table = np.asarray(values, dtype=np.float64)
        if table.ndim == 1:
            table = table.reshape(len(stamps), -1) if len(stamps) else table.reshape(0, 0)
        if table.ndim != 2 or table.shape[0] != stamps.shape[0]:
            raise ValueError(
                f"{stamps.shape[0]} timestamps but values of shape {table.shape}"
            )
        return cls(stamps, table)

    @classmethod
    def from_items(cls, items) -> "SampleBlock":
        """Join stream queue items (sample dicts and blocks, in order) into one block.

        Raises:
            ValueError, TypeError, KeyError: If they don't form one numeric table,
                e.g. samples with different numbers of values.
        """
        parts: list[SampleBlock] = []
        stamps: list = []
        rows: list = []
        for item in items:
            if isinstance(item, SampleBlock):
                if stamps:
                    parts.append(cls.of(stamps, rows))
                    stamps, rows = [], []
                parts.append(item)
            else:
                stamps.append(item["timestamp"])
                rows.append(item["data"])
        if stamps:
            parts.append(cls.of(stamps, rows))
        if not parts:
            return cls.of([], [])
        if len(parts) == 1:
            return parts[0]
        return cls(
            np.concatenate([part.timestamps for part in parts]),
            np.concatenate([part.values for part in parts]),
        )

    def __len__(self) -> int:
        return int(self.timestamps.shape[0])

    def rows(self) -> list[list[float]]:
        """One ``[timestamp, *values]`` list per sample (the CSV and preview row format)."""
        return np.column_stack((self.timestamps, self.values)).tolist()


class DeviceStream:
    """A single named data stream produced by a device.

    A device may expose one or more streams (e.g. a Muse S Athena exposes
    ``EEG``, ``ACCGYRO`` and ``OPTICS``). Each stream owns its own queue,
    sample counter, channel set and sampling rate so that streams sampled at
    different rates can be recorded into separate CSV files concurrently.

    A stream of kind ``MARKERS`` carries events instead of signals: one value
    per sample, the marker number, at irregular times. Its markers go to the
    session's markers CSV (type ``device_marker``) and appear on the plots like
    the GUI's marker buttons; it has no CSV of its own and no health check.
    """

    SIGNALS = "signals"
    MARKERS = "markers"

    def __init__(
        self,
        name: str,
        channel_names: Optional[Iterable[str]] = None,
        signal_details: Optional[Iterable] = None,
        sampling_rate: float = 0.0,
        kind: str = SIGNALS,
    ):
        if kind not in (self.SIGNALS, self.MARKERS):
            raise ValueError(f"Stream kind must be {self.SIGNALS!r} or {self.MARKERS!r}, not {kind!r}")
        self.name = str(name)
        self.kind = kind
        self.data_queue: Queue = Queue()
        self.channel_names: list = list(channel_names or [])
        self.signal_details: list = list(
            signal_details if signal_details is not None else self.channel_names
        )
        self.sampling_rate: float = float(sampling_rate or 0.0)

        self._sample_count = 0
        self._sample_lock = Lock()

    @property
    def is_marker_stream(self) -> bool:
        return self.kind == self.MARKERS

    def get_data_queue(self) -> Queue:
        """Return the queue carrying ``{"timestamp", "data"}`` samples and ``SampleBlock``s."""
        return self.data_queue

    def reset_queue(self) -> None:
        """Replace the queue with a fresh empty one (used on (re)start)."""
        self.data_queue = Queue()

    def increment_sample_count(self, count: int = 1) -> None:
        """Add ``count`` samples to this stream's sample counter (thread-safe)."""
        with self._sample_lock:
            self._sample_count += count

    def put_samples(self, timestamps, values) -> None:
        """Queue many samples at once, as one ``SampleBlock``, and count them.

        ``timestamps``: n acquisition times on the shared clock (see
        docs/signal_synchronization.md); ``values``: n rows of channel values,
        or n values for a single-channel stream.
        """
        block = SampleBlock.of(timestamps, values)
        if len(block):
            self.data_queue.put(block)
            self.increment_sample_count(len(block))

    def get_sample_count(self) -> int:
        """Return the number of samples received on this stream (thread-safe)."""
        with self._sample_lock:
            return self._sample_count

    def reset_sample_count(self) -> None:
        """Reset this stream's sample counter to zero (thread-safe)."""
        with self._sample_lock:
            self._sample_count = 0

    def set_signals_info(
        self,
        channel_names: Iterable[str],
        signal_details: Optional[Iterable] = None,
    ) -> None:
        """Populate channel names and metadata (typically after connect)."""
        self.channel_names = list(channel_names or [])
        self.signal_details = list(
            signal_details if signal_details is not None else self.channel_names
        )

    def set_sampling_rate(self, sampling_rate: float) -> None:
        """Populate the nominal sampling rate (typically after connect)."""
        self.sampling_rate = float(sampling_rate or 0.0)

    def get_signals_info(self) -> tuple:
        """Return ``(channel_names, signal_details)`` for this stream."""
        return list(self.channel_names), list(self.signal_details)

    def get_sampling_rate(self) -> float:
        """Return the nominal sampling rate in Hz for this stream."""
        return float(self.sampling_rate)


class BaseDevice(ABC):
    """Abstract base class for all device implementations.

    A device owns a single connection/lifecycle but can expose **multiple
    named streams** (``DeviceStream``). Lifecycle methods (connect, calibrate,
    start/stop reading, disconnect, restore) operate on the whole device, while
    data plumbing (queues, sample counters, channel info, sampling rates) is
    per-stream and lives on each ``DeviceStream``.

    Device lifecycle:
    1. connect() - Establish connection to device
    2. calibrate() - Perform calibration if requires_calibration is True
    3. start_data_reading() - Begin data acquisition on all enabled streams
    4. stop_data_reading() - Stop data acquisition
    5. disconnect() - Release device connection
    """

    # Override in subclass if device requires calibration
    requires_calibration: bool = False

    # Seconds each lifecycle call may take before the app gives up on the device
    # (its worker process is then ended). See call_timeouts().
    CALL_TIMEOUTS: ClassVar[dict[str, float]] = {
        "connect": 60.0,
        "calibrate": 600.0,
        "start_data_reading": 60.0,
        "stop_data_reading": 30.0,
        "disconnect": 30.0,
        "restore_connection": 120.0,
    }

    # Stream names this device class can expose. Single-stream devices declare
    # exactly one name; multi-stream devices (e.g. Muse) declare several. The
    # GUI reads this to offer a per-stream selection without instantiating.
    AVAILABLE_STREAMS: ClassVar[tuple[str, ...]] = ()

    # How the GUI presents the plugin (configurations list, Add device): one line
    # saying what it records, the name of a Lucide icon in src/ui_common/assets/icons
    # (an unknown name gets a generic one), and whether it needs no hardware.
    DESCRIPTION: ClassVar[str] = ""
    ICON: ClassVar[str] = "activity"
    SIMULATOR: ClassVar[bool] = False

    def __init__(
        self,
        device_name: str,
        manufacturer: str,
        model: str,
        streams: Optional[Iterable[str]] = None,
    ):
        """Initialize the base device.

        Args:
            device_name: Human-readable name for the device
            manufacturer: Manufacturer of the device
            model: Model of the device
            streams: Optional subset of enabled stream names. Subclasses decide
                how to interpret/validate this against ``AVAILABLE_STREAMS``.
        """
        self.device_name = device_name
        self.manufacturer = manufacturer
        self.model = model

        # Enabled stream names as requested by configuration (subclasses
        # validate/interpret this against AVAILABLE_STREAMS).
        self._requested_streams = list(streams) if streams is not None else None
        self.streams: dict[str, DeviceStream] = {}

        self._connected = False
        self._is_reading = False
        self._is_calibrated = False
        self._calibration_report: Optional[dict] = None

        self._restore_lock = Lock()
        self._is_restoring_connection = False

        # Messages for the user (see _notify_user), until the app takes them.
        self._user_notices: list[str] = []
        self._notices_lock = Lock()
        # The battery as last reported (see _set_battery), or None.
        self._battery: Optional[dict] = None
        self._battery_lock = Lock()

        # How long a stream may go without samples before it counts as stalled.
        # Set by the app from the device's settings (src/backend/device_settings.py);
        # None: the session default (RecordingOrchestrator's health_check_interval_s).
        self.health_check_interval_s: Optional[float] = None

    @classmethod
    def available_streams(cls) -> tuple[str, ...]:
        """Return the stream names this device class can expose.

        Used by the GUI to populate per-device stream selection. Subclasses
        with dynamic streams may override.
        """
        return tuple(cls.AVAILABLE_STREAMS)

    @classmethod
    def call_timeouts(cls, config: dict) -> dict[str, float]:
        """Seconds each lifecycle call may take with these settings (constructor kwargs).

        Keys are the lifecycle method names (``connect``, ``calibrate``,
        ``start_data_reading``, ``stop_data_reading``, ``disconnect``,
        ``restore_connection``). A call that takes longer is treated as hung
        and the device's worker process is ended. Evaluated in the app process
        before the device exists, so it must not touch hardware. Override when
        a call can take longer, e.g. because of a user-set discovery timeout,
        and extend ``super().call_timeouts(config)``.
        """
        return dict(cls.CALL_TIMEOUTS)

    @classmethod
    def config_schema(cls) -> tuple[ConfigField, ...]:
        """Return the settings shown in the GUI's Configure popup.

        One ``ConfigField`` per constructor keyword argument the user may set.
        The GUI renders them, seeds new device rows from their defaults and
        checks them with :meth:`validate_config`, so a plugin's settings need
        no GUI code. Devices without settings return ``()``.
        """
        return ()

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        """Return what is wrong with ``config`` (constructor kwargs), as messages.

        The GUI calls this before a session starts and when the Configure
        popup is confirmed, in the GUI process, so it must not touch hardware.
        The default checks the type of each declared setting; override to add
        device rules and extend ``super().validate_config(config)``.
        """
        problems: list[str] = []
        for setting in cls.config_schema():
            if setting.key in config:
                problem = setting.type_problem(config[setting.key])
                if problem:
                    problems.append(problem)
        return problems

    # ------------------------------------------------------------------
    #  Stream registry helpers
    # ------------------------------------------------------------------

    def _add_stream(
        self,
        name: str,
        channel_names: Optional[Iterable[str]] = None,
        signal_details: Optional[Iterable] = None,
        sampling_rate: float = 0.0,
        kind: str = DeviceStream.SIGNALS,
    ) -> DeviceStream:
        """Create and register a ``DeviceStream`` on this device (``kind``: see DeviceStream).

        Raises:
            ValueError: If the name is not a valid stream name (see
                ``src.naming``) or another stream already has it, ignoring case.
        """
        problem = name_problem(str(name))
        if problem:
            raise ValueError(f"[{self.device_name}] Stream name '{name}' {problem}")
        if any(existing.casefold() == str(name).casefold() for existing in self.streams):
            raise ValueError(
                f"[{self.device_name}] Stream name '{name}' is already used "
                "(stream names must be unique, ignoring case)"
            )
        stream = DeviceStream(name, channel_names, signal_details, sampling_rate, kind)
        self.streams[stream.name] = stream
        return stream

    def get_streams(self) -> dict[str, DeviceStream]:
        """Return the device's streams keyed by stream name (ordered)."""
        return self.streams

    def get_stream(self, name: str) -> Optional[DeviceStream]:
        """Return a single stream by name, or None if not present."""
        return self.streams.get(name)

    @abstractmethod
    async def connect(self) -> bool:
        """Discover and connect to the device asynchronously.

        Returns:
            bool: True if connection successful, False otherwise
        """
        pass

    @abstractmethod
    async def disconnect(self) -> bool:
        """Disconnect from the device and cleanup resources asynchronously.

        Returns:
            bool: True if disconnection successful, False otherwise
        """
        pass

    @abstractmethod
    async def calibrate(self) -> bool:
        """Calibrate the device if required.

        This method should be called after connect() and before start_data_reading()
        for devices that set requires_calibration = True. For devices that don't
        require calibration, this can return True immediately.

        Returns:
            bool: True if calibration successful or not needed, False otherwise
        """
        pass

    @abstractmethod
    async def start_data_reading(self) -> bool:
        """Start or resume data acquisition on all enabled streams asynchronously.

        Returns:
            bool: True if started successfully, False otherwise
        """
        pass

    @abstractmethod
    async def stop_data_reading(self) -> bool:
        """Stop data acquisition from the device asynchronously.

        Returns:
            bool: True if stopped successfully, False otherwise
        """
        pass

    @abstractmethod
    def test_connection(self) -> bool:
        """Test if the device is currently connected.

        Returns:
            bool: True if connected, False otherwise
        """
        pass

    @abstractmethod
    async def restore_connection(self) -> bool:
        """Try to restore device connection and resume reading when possible.

        This method is guarded against concurrent execution. If reading was active
        before the restore attempt, data reading is started again after successful
        reconnection. For multi-stream devices the whole device (all enabled
        streams) is restored together.

        Returns:
            bool: True if connection restored successfully, False otherwise
        """
        pass

    def is_connected(self) -> bool:
        """Check if device is connected.

        Returns:
            bool: True if connected, False otherwise
        """
        return self._connected

    def is_reading(self) -> bool:
        """Check if device is currently reading data.

        Returns:
            bool: True if reading, False otherwise
        """
        return self._is_reading

    def is_calibrated(self) -> bool:
        """Check if device is calibrated.

        Returns:
            bool: True if calibrated or calibration not required, False otherwise
        """
        return self._is_calibrated or not self.requires_calibration

    def get_calibration_report(self) -> Optional[dict]:
        """Return optional calibration details for the GUI, or None.

        A plugin may set ``self._calibration_report`` in ``calibrate()`` to a
        plain (picklable) table shown on the calibration screen::

            {"summary": "text line", "columns": [...], "rows": [[...], ...],
             "picture_svg": "<svg ...>",  # optional, shown next to the table
             "files": {"calib.txt": b"..."}}  # optional, see below

        ``files`` (name -> bytes or text): files of this calibration saved with
        each recording started after it, as ``recording_<ts>_<device>_<name>``
        next to its CSVs (e.g. a calibration result file).
        """
        return self._calibration_report

    def _notify_user(self, message: str) -> None:
        """Tell the user something they must know (shown in a popup with an OK button).

        For facts that change how the device is used, not for errors (log those):
        e.g. "the REST API runs on port 54321 instead of 8888". The app picks the
        messages up after connect, start and reconnect attempts; the same message
        is shown once per session. Thread-safe.
        """
        with self._notices_lock:
            self._user_notices.append(str(message))

    def _set_battery(
        self,
        percent: float,
        *,
        charging: Optional[bool] = None,
        minutes_left: Optional[int] = None,
        minutes_to_full: Optional[int] = None,
    ) -> None:
        """Report the battery level, shown in the recording screen's status bar.

        Call it whenever the device tells (e.g. with every packet, or a status
        message); only changes travel to the app. Thread-safe.

        Args:
            percent: 0-100.
            charging: Whether it is charging, if the device says.
            minutes_left: Operation time left on battery, if known.
            minutes_to_full: Charging time left, if known.
        """
        battery = {"percent": float(percent)}
        for key, value in (("charging", charging), ("minutes_left", minutes_left),
                           ("minutes_to_full", minutes_to_full)):
            if value is not None:
                battery[key] = value
        with self._battery_lock:
            self._battery = battery

    def get_battery(self) -> Optional[dict]:
        """The last battery report (``percent`` and optional ``charging``,
        ``minutes_left``, ``minutes_to_full``), or None if the device has none."""
        with self._battery_lock:
            return dict(self._battery) if self._battery else None

    def take_user_notices(self) -> list[str]:
        """The messages for the user since the last call (and forget them)."""
        with self._notices_lock:
            notices, self._user_notices = self._user_notices, []
        return notices

    def get_device_info(self) -> dict:
        """Facts about the hardware, saved in each recording's session manifest.

        Plain values only (they cross the worker boundary and are written as
        JSON). The base reports manufacturer and model; override, extending
        ``super()``, to add what the plugin knows once connected, e.g. serial
        number, firmware or board name. It is read after reading starts, must
        be quick and must not raise.

        An fNIRS device may add ``"fnirs_probe"`` (the HDF5 output's optional SNIRF
        group, ``src/recording_io/hdf5.py``, is written from it)::

            {"stream": "DATA", "length_unit": "mm", "wavelengths": [760, 850],
             "sources": [{"label": "S1", "pos2d": [x, y], "pos3d": [x, y, z]}, ...],
             "detectors": [{"label": "D1", ...}, ...],
             "channels": {"S1-D1 760": {"source": 1, "detector": 1, "kind": "intensity",
                                        "wavelength": 760},
                          "S1-D1 hbo": {"source": 1, "detector": 1, "kind": "hbo"}, ...}}

        ``source``/``detector`` are 1-based positions in those lists; ``kind`` is
        ``intensity``, ``hbo`` or ``hbr``; channels not listed are left out of SNIRF.
        """
        return {"manufacturer": self.manufacturer, "model": self.model}
