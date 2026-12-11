"""
Spectrum C23 Simulator device implementation.

Replays pre-recorded fNIRS data from a CSV file at a configurable sampling
rate, allowing the full recording pipeline to run without a physical device.
"""

import asyncio
import csv
import logging
import re
import threading
import time
from pathlib import Path
from typing import Optional

import pylsl

from ..base_device import BaseDevice
from ..config_schema import ConfigField
from .models import Channel, SessionDetails
from .settings import SIGNAL_FILTER_FIELDS, signal_filter_problems

logger = logging.getLogger(__name__)

# Default path to the bundled simulation data file
_DEFAULT_SIM_DATA = (
    Path(__file__).resolve().parents[4]
    / "assets" / "plugins" / "devices" / "spectrum_c23" / "sim_data.csv"
)

# Regex for column name → (pair, suffix)
_COL_RE = re.compile(r"^(S\d+-D\d+)\s+(760|850|hbo|hbr)$")

_SUFFIX_TO_TYPE = {
    "760": "nirs_raw",
    "850": "nirs_raw",
    "hbo": "nirs_hbo",
    "hbr": "nirs_hbr",
}


class SpectrumC23Sim(BaseDevice):
    """Simulated Spectrum C23 device that replays CSV data in a loop.

    This device:
    - Loads pre-recorded fNIRS data from a CSV file on connect
    - Builds ``SessionDetails`` and ``Channel`` metadata from the CSV header
    - Streams samples into ``data_queue`` at a fixed rate (default 35 Hz)
    - Loops the data indefinitely until stopped
    - Requires no hardware or network connection
    """

    SAMPLING_RATE_HZ = 35.0
    STREAM_NAME = "DATA"
    AVAILABLE_STREAMS = (STREAM_NAME,)
    DESCRIPTION = "Replays a recorded Spectrum C23 session from a CSV file, in a loop. No hardware needed."
    ICON = "repeat"
    SIMULATOR = True

    def __init__(
        self,
        device_name: str = "SpectrumC23Sim",
        csv_path: Optional[str | Path] = None,
        sampling_rate: float = SAMPLING_RATE_HZ,
        read_raw_signals: bool = True,
        read_haemo_signals: bool = True,
        streams=None,
    ):
        """Initialise the simulator.

        Args:
            device_name: Human-readable name for this device instance.
            csv_path:    Path to the simulation CSV file.  When *None* the
                         bundled ``sim_data.csv`` asset is used.
            sampling_rate: Playback frequency in Hz (default 35).
            read_raw_signals: Include nirs_raw channels when True.
            read_haemo_signals: Include nirs_hbo/nirs_hbr channels when True.
            streams: Accepted for interface uniformity; single-stream device.
        """
        if not isinstance(read_raw_signals, bool) or not isinstance(read_haemo_signals, bool):
            raise TypeError("read_raw_signals and read_haemo_signals must be booleans")
        if not (read_raw_signals or read_haemo_signals):
            raise ValueError("At least one of read_raw_signals/read_haemo_signals must be True")

        super().__init__(device_name, manufacturer="Cortivision", model="Spectrum C23 (Sim)")

        self.csv_path = Path(csv_path) if csv_path else _DEFAULT_SIM_DATA
        self.sampling_rate = sampling_rate
        self.read_raw_signals = read_raw_signals
        self.read_haemo_signals = read_haemo_signals

        self.session_details: Optional[SessionDetails] = None
        self._channel_names: list[str] = []
        self._rows: list[list[float]] = []
        self._selected_channel_indices: list[int] = []

        # Single data stream for this device.
        self.stream = self._add_stream(self.STREAM_NAME, sampling_rate=sampling_rate)

        self._thread: Optional[threading.Thread] = None
        self._running = False

    @classmethod
    def config_schema(cls):
        return (
            ConfigField("sampling_rate", cls.SAMPLING_RATE_HZ, help="Playback rate in Hz"),
            *SIGNAL_FILTER_FIELDS,
        )

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        problems = super().validate_config(config) + signal_filter_problems(config)
        rate = config.get("sampling_rate", cls.SAMPLING_RATE_HZ)
        if isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate <= 0:
            problems.append("sampling_rate must be positive")
        return problems

    # ------------------------------------------------------------------
    #  BaseDevice lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> bool:
        """Load CSV data and build channel metadata.

        Returns:
            bool: True if the CSV was loaded successfully.
        """
        logger.info(f"[{self.device_name}] Connecting (loading {self.csv_path.name})...")

        try:
            header, rows = await asyncio.to_thread(self._load_csv)
            self._rows = rows

            # Build metadata from the CSV header (skip "timestamp" column)
            data_columns = header[1:]
            self._channel_names = list(data_columns)
            channels = self._build_channels(data_columns)
            self._selected_channel_indices = self._selected_indices(channels)

            self.session_details = SessionDetails(
                source_id="sim",
                type="NIRS",
                session_id="sim-session",
                device_name=self.device_name,
                source_type="LED",
                detector_type="SiPD",
                serial_number="SIM-000",
                no_sources=3,
                no_detectors=5,
                no_steps_per_frame=0,
                sampling_rate=self.sampling_rate,
                hyperscan=False,
                channels=channels,
            )

            names, details = self._signals_info()
            self.stream.set_signals_info(names, details)
            self.stream.set_sampling_rate(self.sampling_rate)

            self._connected = True
            logger.info(
                f"[{self.device_name}] Connected – "
                f"{len(self._rows)} samples, {len(channels)} channels"
            )
            return True

        except Exception as e:
            logger.error(f"[{self.device_name}] Connection error: {e}")
            return False

    async def disconnect(self) -> bool:
        """Stop playback and release resources."""
        logger.info(f"[{self.device_name}] Disconnecting...")
        try:
            if self._is_reading:
                await self.stop_data_reading()
            self._connected = False
            logger.info(f"[{self.device_name}] Disconnected")
            return True
        except Exception as e:
            logger.error(f"[{self.device_name}] Disconnection error: {e}")
            return False

    async def calibrate(self) -> bool:
        """No calibration needed for simulator."""
        logger.info(f"[{self.device_name}] Calibration not required for simulator")
        self._is_calibrated = True
        return True

    async def start_data_reading(self) -> bool:
        """Start the background playback thread."""
        if not self._connected:
            logger.warning(f"[{self.device_name}] Not connected. Call connect() first.")
            return False

        if self._is_reading:
            logger.warning(f"[{self.device_name}] Already reading")
            return True

        logger.info(f"[{self.device_name}] Starting data playback at {self.sampling_rate} Hz...")

        self._running = True
        self._thread = threading.Thread(target=self._playback_loop, daemon=True)
        self._thread.start()
        self._is_reading = True
        logger.info(f"[{self.device_name}] Data playback started")
        return True

    async def stop_data_reading(self) -> bool:
        """Stop the background playback thread."""
        if not self._is_reading:
            logger.warning(f"[{self.device_name}] Not reading")
            return True

        logger.info(f"[{self.device_name}] Stopping playback...")
        try:
            self._running = False
            if self._thread:
                self._thread.join(timeout=2.0)
                self._thread = None
            self._is_reading = False
            logger.info(f"[{self.device_name}] Playback stopped")
            return True
        except Exception as e:
            logger.error(f"[{self.device_name}] Stop reading error: {e}")
            self._is_reading = False
            return False

    def _signals_info(self) -> tuple:
        """Return channel names and ``Channel`` objects for the data stream.

        Returns:
            tuple: (channel_names, channels)
        """
        if self.session_details and self.session_details.channels:
            channels = self._filtered_channels(self.session_details.channels)
            names = [self._channel_display_name(ch) for ch in channels]
            return names, channels
        return [], []

    def get_device_info(self) -> dict:
        info = super().get_device_info()
        if self.session_details is not None:
            info.update(self.session_details.device_info())
        info["source_file"] = str(self.csv_path)
        return info

    def test_connection(self) -> bool:
        """Simulator is always reachable when connected."""
        return self._connected

    async def restore_connection(self) -> bool:
        """Restore procedure placeholder for Spectrum C23 simulator."""
        return False

    # ------------------------------------------------------------------
    #  Internal helpers
    # ------------------------------------------------------------------

    def _load_csv(self) -> tuple[list[str], list[list[float]]]:
        """Read the simulation CSV from disk (runs in a thread)."""
        if not self.csv_path.exists():
            raise FileNotFoundError(f"Simulation data not found: {self.csv_path}")

        with open(self.csv_path, newline="", encoding="utf-8") as fh:
            reader = csv.reader(fh)
            header = next(reader)
            n_data_cols = len(header) - 1  # exclude "timestamp"
            # Each row: [timestamp, ch0, ch1, …]  → keep only data columns
            # Clip to header width in case rows have a trailing comma/field
            rows = [[float(v) for v in row[1 : n_data_cols + 1]] for row in reader]

        return header, rows

    @staticmethod
    def _build_channels(columns: list[str]) -> list[Channel]:
        """Derive ``Channel`` objects from column names like ``S1-D2 760``."""
        channels: list[Channel] = []
        for col in columns:
            if col == "frame_counter":
                channels.append(Channel(
                    label=col,
                    type="nirs_frame",
                    unit="",
                    subject="",
                    custom_name="",
                    distance=0.0,
                    wavelength=0,
                ))
                continue
            m = _COL_RE.match(col)
            if m:
                pair, suffix = m.group(1), m.group(2)
                ch_type = _SUFFIX_TO_TYPE[suffix]
                wavelength = int(suffix) if suffix.isdigit() else 0
                channels.append(Channel(
                    label=col,
                    type=ch_type,
                    unit="V" if ch_type == "nirs_raw" else "mol/l",
                    subject="",
                    custom_name=pair,
                    distance=0.0,
                    wavelength=wavelength,
                ))
            else:
                channels.append(Channel(label=col))
        return channels

    @staticmethod
    def _channel_display_name(ch: Channel) -> str:
        """Derive a human-readable display name for a channel."""
        if ch.type == "nirs_frame":
            return "frame_counter"
        if ch.type == "nirs_raw" and ch.custom_name:
            return f"{ch.custom_name} {ch.wavelength}"
        if ch.type == "nirs_hbo" and ch.custom_name:
            return f"{ch.custom_name} hbo"
        if ch.type == "nirs_hbr" and ch.custom_name:
            return f"{ch.custom_name} hbr"
        return ch.label

    def _is_channel_enabled(self, channel: Channel) -> bool:
        """Return True when a channel type should be included in output."""
        if channel.type == "nirs_raw":
            return self.read_raw_signals
        if channel.type in ("nirs_hbo", "nirs_hbr"):
            return self.read_haemo_signals
        # Keep all non-raw/non-haemo channels (e.g. frame counter).
        return True

    def _selected_indices(self, channels: list[Channel]) -> list[int]:
        """Compute selected data column indices based on signal filter flags."""
        return [idx for idx, channel in enumerate(channels) if self._is_channel_enabled(channel)]

    def _filtered_channels(self, channels: list[Channel]) -> list[Channel]:
        """Return channel metadata filtered by selected indices."""
        return [channels[idx] for idx in self._selected_channel_indices if idx < len(channels)]

    def _playback_loop(self) -> None:
        """Stream CSV rows into ``data_queue`` at the target rate (runs in background)."""
        interval = 1.0 / self.sampling_rate
        row_count = len(self._rows)
        idx = 0

        next_time = time.perf_counter()

        while self._running:
            now = time.perf_counter()
            if now < next_time:
                time.sleep(next_time - now)

            if self.session_details and self.session_details.channels:
                row_data = [
                    self._rows[idx][col_idx]
                    for col_idx in self._selected_channel_indices
                    if col_idx < len(self._rows[idx])
                ]
            else:
                row_data = self._rows[idx]

            # Stamp with the LSL clock so simulated samples share the same
            # time domain as streams pulled from real LSL inlets.
            self.stream.data_queue.put({
                "timestamp": pylsl.local_clock(),
                "data": row_data,
            })
            self.stream.increment_sample_count()

            idx = (idx + 1) % row_count
            next_time += interval

        logger.info(f"[{self.device_name}] Playback thread exited")
