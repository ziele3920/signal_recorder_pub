"""
DT9800-series USB ADC device implementation (Data Translation Open Layers).

Performs continuous, hardware-clocked analog input through the Open Layers
DataAcq API (``oldaapi64.dll``) via the ctypes bindings in ``oldaapi.py``.
Each configured analog input becomes one named ``DeviceStream`` with its own
sampling rate and a linear volts→engineering-units rescale, recorded to its
own CSV file.

The board has a single A/D clock multiplexed across the channel list, so the
hardware runs at the highest configured rate and lower-rate streams keep every
Nth sample (integer decimation).
"""

import asyncio
import itertools
import logging
import threading
import time
from dataclasses import dataclass

import numpy as np
import pylsl

from src.naming import name_problem

from ..base_device import BaseDevice
from ..config_schema import ConfigField, TableColumn
from ..timebase import TimebaseReconstructor
from . import oldaapi as ol

logger = logging.getLogger(__name__)

# Programmable gains of the DT9800 standard series; tried highest-first so the
# tightest input range covering [min_v, max_v] wins.
_SUPPORTED_GAINS = (8.0, 4.0, 2.0, 1.0)

_CHANNEL_TYPES = {
    "single_ended": ol.OL_CHNT_SINGLEENDED,
    "differential": ol.OL_CHNT_DIFFERENTIAL,
}

_NUM_BUFFERS = 4
_BUFFER_SECONDS = 0.1
_POLL_INTERVAL_S = 0.02

# A new channel row in the GUI's channels table.
_DEFAULT_CHANNEL = {
    "input": 0,
    "name": "CH0",
    "min_v": -10.0,
    "max_v": 10.0,
    "min_value": -10.0,
    "max_value": 10.0,
    "fs": 100.0,
}

_CHANNEL_COLUMNS = (
    TableColumn("input", "Input #", 0),
    TableColumn("name", "Name", "CH0"),
    TableColumn("min_v", "Min V", -10.0),
    TableColumn("max_v", "Max V", 10.0),
    TableColumn("min_value", "Min value", -10.0),
    TableColumn("max_value", "Max value", 10.0),
    TableColumn("fs", "fs [Hz]", 100.0),
)


def _new_channel_row(rows: list[dict]) -> dict:
    """The row "Add channel" appends: the lowest unused input, named after it."""
    used_inputs = {row.get("input") for row in rows}
    next_input = next(i for i in itertools.count() if i not in used_inputs)
    return dict(_DEFAULT_CHANNEL, input=next_input, name=f"CH{next_input}")


@dataclass
class _ChannelConfig:
    """One configured analog input with its scaling and rate settings."""

    input: int
    name: str
    min_v: float
    max_v: float
    min_value: float
    max_value: float
    fs: float
    decim: int = 1
    gain: float = 1.0
    # Linear code→engineering-units transform, filled in once the subsystem
    # range/resolution/encoding are known: value = code * scale + offset.
    scale: float = 1.0
    offset: float = 0.0


def _parse_channels(channels) -> list[_ChannelConfig]:
    """Parse the ``channels`` setting.

    Raises:
        ValueError: With a message for the user (rows numbered from 1, as in
            the GUI's channels table) when the setting is invalid.
    """
    if not isinstance(channels, list) or not channels:
        raise ValueError("Configure at least one channel")

    parsed: list[_ChannelConfig] = []
    for row, raw in enumerate(channels, start=1):
        where = f"Channel row {row}"
        if not isinstance(raw, dict):
            raise ValueError(f"{where} must be a dict")
        try:
            cfg = _ChannelConfig(
                input=int(raw["input"]),
                name=str(raw["name"]).strip(),
                min_v=float(raw["min_v"]),
                max_v=float(raw["max_v"]),
                min_value=float(raw["min_value"]),
                max_value=float(raw["max_value"]),
                fs=float(raw["fs"]),
            )
        except KeyError as exc:
            raise ValueError(f"{where} is missing {exc}") from exc
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{where}: {exc}") from exc

        if cfg.input < 0:
            raise ValueError(f"{where}: Input # must be >= 0")
        # Each channel becomes a stream named after it (and part of a file name).
        problem = name_problem(cfg.name)
        if problem:
            raise ValueError(f"{where}: name '{cfg.name}' {problem}")
        if cfg.max_v <= cfg.min_v:
            raise ValueError(f"{where}: Max V must be greater than Min V")
        if cfg.fs <= 0:
            raise ValueError(f"{where}: fs must be positive")
        parsed.append(cfg)

    names = [cfg.name.casefold() for cfg in parsed]
    if len(set(names)) != len(names):
        raise ValueError("Channel names must be unique (ignoring case)")
    inputs = [cfg.input for cfg in parsed]
    if len(set(inputs)) != len(inputs):
        raise ValueError("Channel input numbers must be unique")
    return parsed


class DT9800(BaseDevice):
    """Data Translation DT9800-series USB ADC (continuous analog input).

    Args:
        device_name: Human-readable name for this device instance.
        board_name: Open Layers board name as shown by the DT Device
            Collection Manager. Empty string selects the first board that
            exposes an A/D subsystem.
        channel_type: ``"single_ended"`` (up to 16 inputs) or
            ``"differential"`` (up to 8 inputs).
        channels: One dict per stream:
            ``{"input": 0, "name": "CH0", "min_v": -10.0, "max_v": 10.0,
            "min_value": -10.0, "max_value": 10.0, "fs": 100.0}``.
            ``[min_v, max_v]`` selects the ADC gain; samples are rescaled
            linearly so min_v→min_value and max_v→max_value.
        streams: Accepted for interface uniformity; streams are defined by
            ``channels``.
    """

    AVAILABLE_STREAMS = ()  # streams are user-defined per configuration
    DESCRIPTION = "Data Translation DT9800-series USB analog input board, one stream per configured input."
    ICON = "cpu"

    def __init__(
        self,
        device_name: str = "DT9800",
        board_name: str = "",
        channel_type: str = "single_ended",
        channels: list[dict] | None = None,
        streams=None,
    ):
        if channel_type not in _CHANNEL_TYPES:
            raise ValueError(
                f"channel_type must be one of {sorted(_CHANNEL_TYPES)}, got {channel_type!r}"
            )

        super().__init__(device_name, manufacturer="Data Translation", model="DT9800")

        self.board_name = str(board_name or "").strip()
        self.channel_type = channel_type
        self.channels = _parse_channels(channels)

        # The single hardware clock runs at the highest configured rate;
        # slower streams keep every Nth sample.
        self.master_fs = max(cfg.fs for cfg in self.channels)
        for cfg in self.channels:
            cfg.decim = max(1, round(self.master_fs / cfg.fs))
            cfg.fs = self.master_fs / cfg.decim
            self._add_stream(cfg.name, channel_names=[cfg.name], sampling_rate=cfg.fs)

        self._hdev: ol.HDEV | None = None
        self._hdass: ol.HDASS | None = None
        self._buffers: list[ol.HBUF] = []
        self._buffer_samples = 0
        self._achieved_per_channel_fs = self.master_fs
        # A/D subsystem facts, known once connected.
        self._bits: int | None = None
        self._encoding: int | None = None
        self._range_v: tuple[float, float] | None = None

        self._thread: threading.Thread | None = None
        self._running = False
        self._frame_counter = 0
        self._timebase: TimebaseReconstructor | None = None

    @classmethod
    def config_schema(cls):
        return (
            ConfigField(
                "board_name", "",
                help="Board name from the DT Device Collection Manager, e.g. DT9803(00); "
                     "empty = the first board with an A/D subsystem",
            ),
            ConfigField(
                "channel_type", "single_ended", choices=tuple(_CHANNEL_TYPES),
                help="single_ended (up to 16 inputs) or differential (up to 8)",
            ),
            ConfigField(
                "channels",
                [dict(_DEFAULT_CHANNEL)],
                label="Channels / Streams",
                help="One row per analog input; each row is recorded as its own stream/CSV",
                columns=_CHANNEL_COLUMNS,
                row_label="channel",
                new_row=_new_channel_row,
                stream_name_column="name",
            ),
        )

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        problems = super().validate_config(config)
        channel_type = config.get("channel_type", "single_ended")
        if channel_type not in _CHANNEL_TYPES:
            problems.append(f"channel_type must be one of: {', '.join(_CHANNEL_TYPES)}")
        channels = config.get("channels")
        if channels is None:
            problems.append("Configure at least one channel")
        elif isinstance(channels, list):  # other types: reported by the base check
            try:
                _parse_channels(channels)
            except ValueError as exc:
                problems.append(str(exc))
        return problems

    # ------------------------------------------------------------------
    #  BaseDevice lifecycle
    # ------------------------------------------------------------------

    async def connect(self) -> bool:
        """Open the board, grab its A/D subsystem and validate the config."""
        logger.info(f"[{self.device_name}] Connecting...")
        try:
            await asyncio.to_thread(self._connect_sync)
            self._connected = True
            logger.info(
                f"[{self.device_name}] Connected to '{self._board_label}' – "
                f"{len(self.channels)} input(s), master rate {self.master_fs} Hz"
            )
            return True
        except Exception as e:
            logger.error(f"[{self.device_name}] Connection error: {e}")
            await asyncio.to_thread(self._release_board)
            return False

    async def disconnect(self) -> bool:
        """Stop acquisition and release the board."""
        logger.info(f"[{self.device_name}] Disconnecting...")
        try:
            if self._is_reading:
                await self.stop_data_reading()
            await asyncio.to_thread(self._release_board)
            self._connected = False
            logger.info(f"[{self.device_name}] Disconnected")
            return True
        except Exception as e:
            logger.error(f"[{self.device_name}] Disconnection error: {e}")
            return False

    async def calibrate(self) -> bool:
        """No runtime calibration; the DT9800 is factory-calibrated."""
        logger.info(f"[{self.device_name}] Calibration not required")
        self._is_calibrated = True
        return True

    async def start_data_reading(self) -> bool:
        """Configure the subsystem, start the hardware and the reader thread."""
        if not self._connected or self._hdass is None:
            logger.warning(f"[{self.device_name}] Not connected. Call connect() first.")
            return False

        if self._is_reading:
            logger.warning(f"[{self.device_name}] Already reading")
            return True

        logger.info(
            f"[{self.device_name}] Starting acquisition at {self.master_fs} Hz "
            f"x {len(self.channels)} channel(s)..."
        )

        for stream in self.streams.values():
            stream.reset_queue()
            stream.reset_sample_count()
        self._frame_counter = 0

        try:
            await asyncio.to_thread(self._configure_and_start)
        except Exception as e:
            logger.error(f"[{self.device_name}] Start reading error: {e}")
            await asyncio.to_thread(self._teardown_acquisition)
            return False

        # The achieved per-channel rate is measured from the coerced hardware
        # clock in _configure_and_start, so rate estimation stays off.
        self._timebase = TimebaseReconstructor(
            self._achieved_per_channel_fs, estimate_rate=False
        )

        self._running = True
        self._thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._thread.start()
        self._is_reading = True
        logger.info(f"[{self.device_name}] Data reading started")
        return True

    async def stop_data_reading(self) -> bool:
        """Stop the reader thread and the hardware acquisition."""
        if not self._is_reading:
            logger.warning(f"[{self.device_name}] Not reading")
            return True

        logger.info(f"[{self.device_name}] Stopping acquisition...")
        try:
            self._running = False
            if self._thread:
                self._thread.join(timeout=2.0)
                self._thread = None
            await asyncio.to_thread(self._teardown_acquisition)
            self._is_reading = False
            logger.info(f"[{self.device_name}] Acquisition stopped")
            return True
        except Exception as e:
            logger.error(f"[{self.device_name}] Stop reading error: {e}")
            self._is_reading = False
            return False

    def get_device_info(self) -> dict:
        info = {
            **super().get_device_info(),
            "board": self.board_name or None,
            "channel_type": self.channel_type,
            "rate_per_channel_hz": self._achieved_per_channel_fs,
        }
        if self._bits is not None:
            info["resolution_bits"] = self._bits
            info["encoding"] = "2's complement" if self._encoding == ol.OL_ENC_2SCOMP else "binary"
        if self._range_v is not None:
            info["input_range_v"] = list(self._range_v)
        info["gains"] = {cfg.name: cfg.gain for cfg in self.channels}
        return info

    def test_connection(self) -> bool:
        """Board handles stay valid while the USB device is attached."""
        return self._connected

    async def restore_connection(self) -> bool:
        """Re-open the board after a stall (e.g. USB unplug) and resume."""
        with self._restore_lock:
            if self._is_restoring_connection:
                logger.warning(f"[{self.device_name}] Restore connection already in progress")
                return False
            self._is_restoring_connection = True

        try:
            await self.stop_data_reading()
            await self.disconnect()
            if await self.connect():
                if await self.start_data_reading():
                    return True
        except Exception as e:
            logger.error(f"[{self.device_name}] Restore connection error: {e}")
        finally:
            with self._restore_lock:
                self._is_restoring_connection = False
        return False

    # ------------------------------------------------------------------
    #  Board / subsystem management (blocking; called via asyncio.to_thread)
    # ------------------------------------------------------------------

    @property
    def _board_label(self) -> str:
        return self.board_name or "auto"

    def _connect_sync(self) -> None:
        api = ol.get_api()

        boards = api.enum_board_names()
        if not boards:
            raise RuntimeError(
                "No Open Layers boards found. Check the USB connection and the "
                "DT Device Collection Manager."
            )

        if self.board_name:
            candidates = [b for b in boards if b.casefold() == self.board_name.casefold()]
            if not candidates:
                raise RuntimeError(
                    f"Board '{self.board_name}' not found. Available: {', '.join(boards)}"
                )
        else:
            candidates = boards

        last_error: Exception | None = None
        for name in candidates:
            try:
                hdev = api.initialize(name)
            except ol.OpenLayersError as exc:
                last_error = exc
                continue
            if api.get_dev_caps(hdev, ol.OLDC_ADELEMENTS) < 1:
                api.olDaTerminate(hdev)
                last_error = RuntimeError(f"Board '{name}' has no A/D subsystem")
                continue
            self._hdev = hdev
            self.board_name = name
            break
        else:
            raise RuntimeError(f"Could not open any A/D board: {last_error}")

        self._hdass = api.get_ad_subsystem(self._hdev)

        max_chans_cap = (
            ol.OLSSC_MAXSECHANS if self.channel_type == "single_ended" else ol.OLSSC_MAXDICHANS
        )
        max_channels = api.get_ss_caps(self._hdass, max_chans_cap)
        for cfg in self.channels:
            if cfg.input >= max_channels:
                raise ValueError(
                    f"Channel '{cfg.name}': input {cfg.input} exceeds the board's "
                    f"{max_channels} {self.channel_type} channels"
                )

        self._resolve_gains_and_scaling(api)

        for cfg in self.channels:
            stream = self.streams[cfg.name]
            stream.set_signals_info(
                [cfg.name],
                [
                    f"AIN{cfg.input}, gain {cfg.gain:g}, "
                    f"[{cfg.min_v:g}..{cfg.max_v:g}] V -> "
                    f"[{cfg.min_value:g}..{cfg.max_value:g}], {cfg.fs:g} Hz"
                ],
            )
            stream.set_sampling_rate(cfg.fs)

    def _resolve_gains_and_scaling(self, api) -> None:
        """Pick a gain per channel and precompute the code→value transform."""
        base_min, base_max = api.get_range(self._hdass)
        bits = api.get_resolution(self._hdass)
        encoding = api.get_encoding(self._hdass)
        full_scale = 2 ** bits

        for cfg in self.channels:
            for gain in _SUPPORTED_GAINS:
                if base_min / gain <= cfg.min_v and cfg.max_v <= base_max / gain:
                    cfg.gain = gain
                    break
            else:
                raise ValueError(
                    f"Channel '{cfg.name}': range [{cfg.min_v}, {cfg.max_v}] V exceeds "
                    f"the board's input range [{base_min}, {base_max}] V"
                )

            # volts(code) for binary encoding: base_min/g + code * span/g / 2^bits;
            # for 2's complement codes are sign-converted first, centred on 0 V.
            volts_per_code = (base_max - base_min) / cfg.gain / full_scale
            units_per_volt = (cfg.max_value - cfg.min_value) / (cfg.max_v - cfg.min_v)
            cfg.scale = volts_per_code * units_per_volt
            if encoding == ol.OL_ENC_2SCOMP:
                volts_at_zero = 0.0
            else:
                volts_at_zero = base_min / cfg.gain
            cfg.offset = cfg.min_value + (volts_at_zero - cfg.min_v) * units_per_volt

        self._bits = bits
        self._encoding = encoding
        self._range_v = (base_min, base_max)

    def _configure_and_start(self) -> None:
        api = ol.get_api()
        hdass = self._hdass
        n = len(self.channels)

        api.olDaSetChannelType(hdass, _CHANNEL_TYPES[self.channel_type])
        api.olDaSetDataFlow(hdass, ol.OL_DF_CONTINUOUS)
        api.olDaSetChannelListSize(hdass, n)
        for entry, cfg in enumerate(self.channels):
            api.olDaSetChannelListEntry(hdass, entry, cfg.input)
            api.olDaSetGainListEntry(hdass, entry, cfg.gain)
        api.olDaSetTrigger(hdass, ol.OL_TRG_SOFT)
        api.olDaSetClockSource(hdass, ol.OL_CLK_INTERNAL)
        # The A/D clock paces individual conversions through the channel list,
        # so the per-channel rate is clock / list size.
        api.olDaSetClockFrequency(hdass, self.master_fs * n)
        api.olDaSetWrapMode(hdass, ol.OL_WRP_NONE)
        api.olDaConfig(hdass)

        achieved_clock = api.get_clock_frequency(hdass)
        self._achieved_per_channel_fs = achieved_clock / n
        if abs(self._achieved_per_channel_fs - self.master_fs) > 1e-6:
            logger.warning(
                f"[{self.device_name}] Clock coerced: requested {self.master_fs} Hz/channel, "
                f"achieved {self._achieved_per_channel_fs:.6g} Hz/channel"
            )
        for cfg in self.channels:
            self.streams[cfg.name].set_sampling_rate(self._achieved_per_channel_fs / cfg.decim)

        frames_per_buffer = max(1, round(self._achieved_per_channel_fs * _BUFFER_SECONDS))
        self._buffer_samples = frames_per_buffer * n
        self._buffers = []
        try:
            for _ in range(_NUM_BUFFERS):
                hbuf = api.alloc_buffer(self._buffer_samples)
                self._buffers.append(hbuf)
                api.olDaPutBuffer(hdass, hbuf)
            api.olDaStart(hdass)
        except Exception:
            self._teardown_acquisition()
            raise

    def _teardown_acquisition(self) -> None:
        """Abort the operation and reclaim all buffers (best-effort)."""
        api = ol.get_api()
        hdass = self._hdass
        if hdass is not None:
            try:
                api.olDaAbort(hdass)
            except ol.OpenLayersError:
                pass
            try:
                api.olDaFlushBuffers(hdass)
                while api.try_get_buffer(hdass) is not None:
                    pass
            except ol.OpenLayersError:
                pass
        for hbuf in self._buffers:
            try:
                api.olDmFreeBuffer(hbuf)
            except ol.OpenLayersError:
                pass
        self._buffers = []

    def _release_board(self) -> None:
        """Release the subsystem and board handles (best-effort)."""
        if self._hdass is None and self._hdev is None:
            return
        api = ol.get_api()
        if self._hdass is not None:
            try:
                api.olDaReleaseDASS(self._hdass)
            except ol.OpenLayersError:
                pass
            self._hdass = None
        if self._hdev is not None:
            try:
                api.olDaTerminate(self._hdev)
            except ol.OpenLayersError:
                pass
            self._hdev = None

    # ------------------------------------------------------------------
    #  Reader thread
    # ------------------------------------------------------------------

    def _reader_loop(self) -> None:
        """Drain done buffers, convert samples and feed the stream queues."""
        api = ol.get_api()
        hdass = self._hdass
        n = len(self.channels)
        raw = np.empty(self._buffer_samples, dtype=np.uint16)

        while self._running:
            try:
                hbuf = api.try_get_buffer(hdass)
                if hbuf is None:
                    time.sleep(_POLL_INTERVAL_S)
                    continue

                valid = api.get_valid_samples(hbuf)
                valid = min(valid, raw.size)
                if valid:
                    api.olDmCopyFromBuffer(hbuf, raw.ctypes.data, valid)
                t_done = pylsl.local_clock()
                # Recycle before processing so the hardware never starves.
                api.olDaPutBuffer(hdass, hbuf)
            except ol.OpenLayersError as e:
                logger.error(f"[{self.device_name}] Acquisition error: {e}")
                break

            frames = valid // n
            if frames == 0:
                continue
            self._process_frames(raw[: frames * n].reshape(frames, n), t_done)

        logger.info(f"[{self.device_name}] Reader thread exited")

    def _process_frames(self, codes: np.ndarray, t_done: float) -> None:
        """Convert one buffer of interleaved frames and push them per stream."""
        frames = codes.shape[0]
        start_frame = self._frame_counter
        self._frame_counter += frames

        # Timestamps come from the hardware frame counter so they stay strictly
        # monotonic with exact 1/fs spacing; stamping each buffer with the wall
        # clock would jitter by the polling latency (more than one sample
        # period). The shared reconstructor anchors the counter to the LSL clock
        # via the lower envelope of (t_done - frame/fs): the buffer's last frame
        # is the freshest sample, and its drain time t_done bounds acquisition
        # time from above, so the anchor tracks ADC-vs-PC clock drift without the
        # late bias of steering symmetrically toward t_done.
        self._timebase.update(start_frame + frames - 1, t_done)
        timestamps = self._timebase.times(start_frame, frames)

        for idx, cfg in enumerate(self.channels):
            column = codes[:, idx].astype(np.float64)
            if self._encoding == ol.OL_ENC_2SCOMP:
                half = 1 << (self._bits - 1)
                column = np.where(column >= half, column - (1 << self._bits), column)
            values = column * cfg.scale + cfg.offset

            if cfg.decim > 1:
                # Keep frames whose absolute index is a multiple of decim.
                kept = slice((-start_frame) % cfg.decim, frames, cfg.decim)
            else:
                kept = slice(None)

            # One block per buffer and channel, not one queue item per sample.
            self.streams[cfg.name].put_samples(timestamps[kept], values[kept])
