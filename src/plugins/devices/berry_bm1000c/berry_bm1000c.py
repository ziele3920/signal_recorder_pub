"""Berry BM1000C pulse oximeter over Bluetooth LE (protocol v1.5, see protocol.py).

Each packet is one sample of every value. Two streams, each optional:

- ``PPG``: the pleth wave and the infrared ADC sample (the signal to analyse),
- ``VITALS``: SpO2, pulse rate, RR interval, perfusion index (averaged and
  real time), the status bits and the battery level.

Both run at the packet rate (setting ``sampling_rate``: 1, 50, 100 or 200 Hz).
Values the device marks as missing are NaN. Timestamps come from the packet
index (8 bits, +1 per packet) anchored to ``pylsl.local_clock()`` with the shared
``TimebaseReconstructor``: Bluetooth delivers packets in bursts, so their arrival
times are not their acquisition times, and lost packets leave real gaps.

The oximeter is the one the setting ``device`` names (its address, the address's
last digits or part of its Bluetooth name) or, if empty, the closest one found
(strongest signal) that no other device row uses.
"""

import asyncio
import logging
import re

import pylsl
from bleak import BleakClient, BleakScanner

from ..address_lock import AddressLock
from ..base_device import BaseDevice
from ..config_schema import ConfigField
from ..timebase import TimebaseReconstructor
from . import protocol as berry

logger = logging.getLogger(__name__)

RATES = (1, 50, 100, 200)
WAVEFORMS = {"filtered": berry.ADC_FILTERED, "original": berry.ADC_ORIGINAL}
BLE_CONNECT_TIMEOUT_S = 30.0
VERSION_WAIT_S = 1.5

PPG_CHANNELS = {
    "pleth": {"description": "Plethysmography wave (PlethWave), 1-100", "no_value_code": 0},
    "ir_adc": {"description": "Infrared light ADC sample (signed int32)"},
}
VITALS_CHANNELS = {
    "spo2": {"description": "Averaged blood oxygen saturation", "unit": "%", "no_value_code": 127},
    "spo2_real": {"description": "Real-time blood oxygen saturation", "unit": "%", "no_value_code": 127},
    "pulse_rate": {"description": "Averaged pulse rate", "unit": "bpm", "no_value_code": 255},
    "pulse_rate_real": {"description": "Real-time pulse rate", "unit": "bpm", "no_value_code": 255},
    "rr_interval_ms": {"description": "RR interval (device value x 5 ms)", "unit": "ms", "no_value_code": 0},
    "perfusion_index": {"description": "Averaged perfusion index", "unit": "permille", "no_value_code": 0},
    "perfusion_index_real": {"description": "Real-time perfusion index", "unit": "permille", "no_value_code": 0},
    "status": {"description": "Status bits: 1 sensor off, 2 no finger, 4 no pulse signal, 8 pulse beat"},
    "battery": {"description": "Battery level", "unit": "%"},
}


def matches_device(wanted: str, address: str, name: str) -> bool:
    """Whether the ``device`` setting names this oximeter.

    It may be the full address (any separators), its last digits (e.g. ``B22F``)
    or part of the Bluetooth name, ignoring case.
    """
    wanted = wanted.strip().lower()
    if not wanted:
        return False
    compact = re.sub(r"[^0-9a-f]", "", wanted)
    address_compact = re.sub(r"[^0-9a-f]", "", address.lower())
    if compact and re.fullmatch(r"[0-9a-f:\-. ]+", wanted) and address_compact.endswith(compact):
        return True
    return wanted in (name or "").lower()


def is_berry(advertisement, name: str) -> bool:
    """An oximeter speaking this protocol: it advertises the service, or a Berry name."""
    uuids = {uuid.lower() for uuid in (advertisement.service_uuids or [])}
    return berry.COMM_SERVICE in uuids or (name or "").lower().startswith(("berry", "bm1000"))


class BerryBM1000C(BaseDevice):
    """Berry BM1000C pulse oximeter (Bluetooth LE, protocol v1.5)."""

    PPG_STREAM = "PPG"
    VITALS_STREAM = "VITALS"
    AVAILABLE_STREAMS = (PPG_STREAM, VITALS_STREAM)
    DESCRIPTION = "Berry BM1000C pulse oximeter over Bluetooth LE: pleth wave, SpO2, pulse rate and battery."
    ICON = "heart-pulse"

    def __init__(
        self,
        device_name: str = "BerryBM1000C",
        device: str = "",
        sampling_rate: int = 200,
        adc_waveform: str = "filtered",
        scan_timeout_s: float = 10.0,
        streams=None,
    ):
        """
        Args:
            device: Which oximeter: its address (00:A0:50:19:B2:2F), the address's
                last digits (B22F) or part of its Bluetooth name; empty = the
                closest one found that no other device row uses.
            sampling_rate: Packets per second: 1, 50, 100 or 200.
            adc_waveform: ``filtered`` or ``original`` infrared ADC samples.
            scan_timeout_s: How long to look for oximeters before connecting.
            streams: Which of ``PPG`` and ``VITALS`` to record; None: both.
        """
        if int(sampling_rate) not in RATES:
            raise ValueError(f"sampling_rate must be one of {', '.join(map(str, RATES))} Hz")
        if adc_waveform not in WAVEFORMS:
            raise ValueError(f"adc_waveform must be one of {', '.join(WAVEFORMS)}")
        wanted = None if streams is None else {str(s).casefold() for s in streams}
        if wanted is not None and not wanted & {n.casefold() for n in self.AVAILABLE_STREAMS}:
            raise ValueError(f"Select at least one of {', '.join(self.AVAILABLE_STREAMS)}")

        super().__init__(device_name, manufacturer="Berry", model="BM1000C")
        self.device_id = str(device or "").strip()
        self.fs = int(sampling_rate)
        self.adc_waveform = adc_waveform
        self.scan_timeout_s = float(scan_timeout_s)

        def stream(name, channels):
            if wanted is not None and name.casefold() not in wanted:
                return None
            details = [dict(details) for details in channels.values()]
            if name == self.PPG_STREAM:
                details[1]["waveform"] = adc_waveform
            return self._add_stream(name, list(channels), details, sampling_rate=self.fs)

        self.ppg = stream(self.PPG_STREAM, PPG_CHANNELS)
        self.vitals = stream(self.VITALS_STREAM, VITALS_CHANNELS)

        self._ble_device = None
        self._address: str | None = None
        self._bluetooth_name: str | None = None
        self._rssi: int | None = None
        self._lock: AddressLock | None = None
        self._client: BleakClient | None = None
        self._versions: dict[str, str] = {}
        self._splitter = berry.PacketSplitter()
        self._frames: berry.FrameCounter | None = None
        self._timebase: TimebaseReconstructor | None = None
        self._streaming = False
        self._rate_warned = False
        self._battery_percent: int | None = None

    @classmethod
    def config_schema(cls):
        return (
            ConfigField(
                "device", "", label="Device (address, last digits or name)",
                help="Which oximeter: its Bluetooth address (00:A0:50:19:B2:2F), the address's last "
                     "digits (B22F) or part of its Bluetooth name; empty = the closest one found",
            ),
            ConfigField("sampling_rate", 200, label="Sampling rate [Hz]",
                        help="Packets per second: 1, 50, 100 or 200"),
            ConfigField("adc_waveform", "filtered", choices=tuple(WAVEFORMS),
                        help="Infrared ADC sample: the device's filtered or original waveform"),
            ConfigField("scan_timeout_s", 10.0, label="Search time [s]",
                        help="How long to look for oximeters before connecting"),
        )

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        problems = super().validate_config(config)
        rate = config.get("sampling_rate", 200)
        if isinstance(rate, int) and not isinstance(rate, bool) and rate not in RATES:
            problems.append(f"sampling_rate must be one of {', '.join(map(str, RATES))} Hz")
        waveform = config.get("adc_waveform", "filtered")
        if isinstance(waveform, str) and waveform not in WAVEFORMS:
            problems.append(f"adc_waveform must be one of {', '.join(WAVEFORMS)}")
        scan = config.get("scan_timeout_s", 10.0)
        if isinstance(scan, (int, float)) and not isinstance(scan, bool) and scan <= 0:
            problems.append("scan_timeout_s must be positive")
        return problems

    @classmethod
    def call_timeouts(cls, config: dict) -> dict[str, float]:
        scan = config.get("scan_timeout_s", 10.0)
        scan = float(scan) if isinstance(scan, (int, float)) else 10.0
        open_s = BLE_CONNECT_TIMEOUT_S + 2 * VERSION_WAIT_S + 10.0
        timeouts = super().call_timeouts(config)
        timeouts["connect"] = max(timeouts["connect"], scan + open_s + 30.0)
        timeouts["restore_connection"] = max(timeouts["restore_connection"], open_s + 30.0)
        return timeouts

    # ------------------------------------------------------------------
    #  Connect / disconnect
    # ------------------------------------------------------------------

    async def connect(self) -> bool:
        try:
            await self._find()
            await self._open()
        except Exception as exc:
            logger.error("[%s] Connection failed: %s", self.device_name, exc)
            await self._close()
            return False
        self._connected = True
        logger.info(
            "[%s] Connected to %s (%s, RSSI %s dBm, software %s, hardware %s)",
            self.device_name, self._bluetooth_name or "?", self._address, self._rssi,
            self._versions.get("software", "?"), self._versions.get("hardware", "?"),
        )
        return True

    async def _find(self) -> None:
        """Pick the oximeter (and claim it, so no other device row takes it)."""
        what = f"'{self.device_id}'" if self.device_id else "the closest Berry oximeter"
        logger.info("[%s] Looking for %s (%.0f s)...", self.device_name, what, self.scan_timeout_s)
        found = await BleakScanner.discover(timeout=self.scan_timeout_s, return_adv=True)
        candidates = []
        for address, (ble_device, advertisement) in found.items():
            name = advertisement.local_name or ble_device.name or ""
            if self.device_id:
                chosen = matches_device(self.device_id, address, name)
            else:
                chosen = is_berry(advertisement, name)
            if chosen:
                candidates.append((advertisement.rssi, address, name, ble_device))
        if not candidates:
            raise RuntimeError(
                f"{what} was not found within {self.scan_timeout_s:.0f} s. Is it switched on, "
                "near this PC, and not connected to another program (e.g. a phone app)?"
            )
        candidates.sort(key=lambda candidate: candidate[0], reverse=True)  # strongest signal first
        for rssi, address, name, ble_device in candidates:
            lock = AddressLock("berry", address)
            if lock.acquire():
                self._lock = lock
                self._ble_device, self._address, self._bluetooth_name, self._rssi = ble_device, address, name, rssi
                return
        raise RuntimeError(
            f"every oximeter found ({', '.join(c[1] for c in candidates)}) is used by another device row"
        )

    async def _open(self) -> None:
        """Connect over Bluetooth, read the versions, set the waveform and rate."""
        self._client = BleakClient(
            self._ble_device or self._address,
            disconnected_callback=self._on_disconnected,
            timeout=BLE_CONNECT_TIMEOUT_S,
        )
        await self._client.connect()
        await self._client.start_notify(berry.SEND_CHARACTERISTIC, self._on_notification)
        for command, kind in ((berry.GET_SOFTWARE_VERSION, "software"), (berry.GET_HARDWARE_VERSION, "hardware")):
            await self._command(command)
            for _ in range(int(VERSION_WAIT_S / 0.05)):
                if kind in self._versions:
                    break
                await asyncio.sleep(0.05)
        await self._command(WAVEFORMS[self.adc_waveform])
        await self._command(berry.RATE_COMMANDS[self.fs])

    async def _command(self, command: int) -> None:
        await self._client.write_gatt_char(berry.RECEIVE_CHARACTERISTIC, bytes([command]), response=False)

    async def _close(self) -> None:
        self._streaming = False
        client, self._client = self._client, None
        if client is not None:
            try:
                await client.disconnect()
            except Exception as exc:
                logger.warning("[%s] Bluetooth disconnect failed: %s", self.device_name, exc)

    def _on_disconnected(self, client) -> None:
        if client is self._client:
            logger.warning("[%s] Bluetooth connection lost", self.device_name)

    async def disconnect(self) -> bool:
        await self._close()
        if self._lock is not None:
            self._lock.release()
            self._lock = None
        self._connected = False
        self._is_reading = False
        logger.info("[%s] Disconnected", self.device_name)
        return True

    async def calibrate(self) -> bool:
        self._is_calibrated = True  # nothing to calibrate
        return True

    def test_connection(self) -> bool:
        return self._client is not None and self._client.is_connected

    def get_device_info(self) -> dict:
        info = {
            **super().get_device_info(),
            "address": self._address,
            "bluetooth_name": self._bluetooth_name,
            "rssi_dbm": self._rssi,
            "sampling_rate_hz": self.fs,
            "adc_waveform": self.adc_waveform,
        }
        for kind, version in self._versions.items():
            info[f"{kind}_version"] = version
        return {key: value for key, value in info.items() if value is not None}

    # ------------------------------------------------------------------
    #  Reading
    # ------------------------------------------------------------------

    async def start_data_reading(self) -> bool:
        if not self.test_connection():
            logger.warning("[%s] Not connected", self.device_name)
            return False
        self._frames = berry.FrameCounter(self.fs)
        # Bluetooth delivers in bursts: the packet counter, not the arrival, is the clock.
        self._timebase = TimebaseReconstructor(self.fs, estimate_rate=True)
        self._rate_warned = False
        for stream in self.streams.values():
            stream.reset_queue()
            stream.reset_sample_count()
        self._streaming = True
        self._is_reading = True
        logger.info("[%s] Reading at %d Hz", self.device_name, self.fs)
        return True

    async def stop_data_reading(self) -> bool:
        self._streaming = False
        self._is_reading = False
        return True

    async def restore_connection(self) -> bool:
        """Connect to the same oximeter again; reading goes on with continuous timestamps."""
        with self._restore_lock:
            if self._is_restoring_connection:
                return False
            self._is_restoring_connection = True
        try:
            reading = self._is_reading
            await self._close()
            self._ble_device = None  # a fresh connection by address
            self._splitter = berry.PacketSplitter()
            await self._open()
            self._streaming = reading
            logger.info("[%s] Connection restored", self.device_name)
            return True
        except Exception as exc:
            logger.error("[%s] Restore failed: %s", self.device_name, exc)
            return False
        finally:
            with self._restore_lock:
                self._is_restoring_connection = False

    def _on_notification(self, _sender, data) -> None:
        arrival = pylsl.local_clock()
        for raw in self._splitter.feed(bytes(data)):
            version = berry.parse_version(raw)
            if version is not None:
                self._versions[version[0]] = version[1]
                continue
            packet = berry.parse_packet(raw)
            if packet is None:
                continue
            if packet.battery != self._battery_percent:
                self._battery_percent = packet.battery
                self._set_battery(packet.battery)  # shown in the status bar
            if not self._streaming:
                continue
            frame = self._frames.advance(packet.index, arrival)
            if frame is None:
                continue  # duplicate
            if packet.packet_rate != self.fs and not self._rate_warned:
                self._rate_warned = True
                logger.warning(
                    "[%s] The oximeter sends at %d Hz, not the %d Hz set", self.device_name,
                    packet.packet_rate, self.fs,
                )
            timestamp = self._timebase.timestamp(frame, arrival)
            if self.ppg is not None:
                self.ppg.data_queue.put({"timestamp": timestamp, "data": [packet.pleth, float(packet.ir_adc)]})
                self.ppg.increment_sample_count()
            if self.vitals is not None:
                self.vitals.data_queue.put({"timestamp": timestamp, "data": [
                    packet.spo2, packet.spo2_real, packet.pulse_rate, packet.pulse_rate_real,
                    packet.rr_interval_ms, packet.perfusion_index, packet.perfusion_index_real,
                    float(packet.status), float(packet.battery),
                ]})
                self.vitals.increment_sample_count()
