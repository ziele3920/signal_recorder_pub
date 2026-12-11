"""Berry pulse oximeter Bluetooth LE protocol v1.5 (local/doc/Berry Protocol V1.5.pdf).

The device sends 20-byte packets as notifications of the "Send" characteristic,
at 1, 50, 100 or 200 packets per second; the host writes one-byte commands to
the "Receive" characteristic. Each packet is one sample of every value.
"""

import math
from dataclasses import dataclass

COMM_SERVICE = "49535343-fe7d-4ae5-8fa9-9fafd205e455"
SEND_CHARACTERISTIC = "49535343-1e4d-4bd9-ba61-23c647249616"  # device -> host (notify)
RECEIVE_CHARACTERISTIC = "49535343-8841-43f4-a8d4-ecbe34729bb3"  # host -> device commands

PACKET_LENGTH = 20
HEAD = b"\xff\xaa"

RATE_COMMANDS = {1: 0xF3, 50: 0xF0, 100: 0xF1, 200: 0xF2}
ADC_ORIGINAL = 0xF4  # ADCSample is the original sampling waveform
ADC_FILTERED = 0xF5  # ADCSample is the filtered sampling waveform
STOP_SENDING = 0xF6
GET_SOFTWARE_VERSION = 0xFF
GET_HARDWARE_VERSION = 0xFE

# Status bits.
SENSOR_OFF, NO_FINGER, NO_PULSE, PULSE_BEAT = 0x01, 0x02, 0x04, 0x08

NAN = math.nan


@dataclass(frozen=True)
class Packet:
    """One data packet; values the device marks as missing are NaN."""

    index: int  # 0..255, +1 per packet
    status: int
    spo2: float  # %
    spo2_real: float
    pulse_rate: float  # bpm
    pulse_rate_real: float
    rr_interval_ms: float
    perfusion_index: float  # per mille
    perfusion_index_real: float
    pleth: float
    ir_adc: int  # infrared ADC sample, signed int32
    battery: int  # %
    packet_rate: int  # Hz the device says it sends at


def checksum_ok(raw: bytes) -> bool:
    return len(raw) == PACKET_LENGTH and sum(raw[:19]) % 256 == raw[19]


def _or_nan(value: int, missing: int) -> float:
    return NAN if value == missing else float(value)


def parse_version(raw: bytes) -> tuple[str, str] | None:
    """``("software" | "hardware", "V1.04.00.36")`` for a version packet, else None.

    A version packet has 'S' or 'H' where data packets have their index, then an
    ASCII text padded with zeros; byte 18, a data packet's (never zero) packet
    rate, is padding.
    """
    if not checksum_ok(raw) or raw[:2] != HEAD or raw[2] not in (0x53, 0x48) or raw[18] != 0:
        return None
    text = bytes(raw[3:19]).split(b"\x00", 1)[0]
    if not text.startswith(b"V") or not all(32 <= b < 127 for b in text):
        return None
    return ("software" if raw[2] == 0x53 else "hardware"), text.decode("ascii")


def parse_packet(raw: bytes) -> Packet | None:
    """The data packet in ``raw``, or None (bad checksum, version packet)."""
    if not checksum_ok(raw) or raw[:2] != HEAD or parse_version(raw) is not None:
        return None
    rr = int.from_bytes(raw[8:10], "little")
    return Packet(
        index=raw[2],
        status=raw[3],
        spo2=_or_nan(raw[4], 127),
        spo2_real=_or_nan(raw[5], 127),
        pulse_rate=_or_nan(raw[6], 255),
        pulse_rate_real=_or_nan(raw[7], 255),
        rr_interval_ms=NAN if rr == 0 else rr * 5.0,  # in samples of 5 ms
        perfusion_index=_or_nan(raw[10], 0),
        perfusion_index_real=_or_nan(raw[11], 0),
        pleth=_or_nan(raw[12], 0),
        ir_adc=int.from_bytes(raw[13:17], "little", signed=True),
        battery=raw[17],
        packet_rate=raw[18],
    )


class PacketSplitter:
    """Cuts notification bytes into 20-byte packets (head + valid checksum).

    A notification normally carries exactly one packet; this also copes with
    several per notification, packets split across notifications and stray bytes.
    """

    def __init__(self):
        self._buffer = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self._buffer += data
        packets = []
        while True:
            start = self._buffer.find(HEAD)
            if start < 0:
                del self._buffer[:-1]  # keep a trailing 0xff: the head may continue
                return packets
            if len(self._buffer) - start < PACKET_LENGTH:
                del self._buffer[:start]
                return packets
            raw = bytes(self._buffer[start:start + PACKET_LENGTH])
            if checksum_ok(raw):
                packets.append(raw)
                del self._buffer[:start + PACKET_LENGTH]
            else:
                del self._buffer[:start + 1]  # not a packet head after all


class FrameCounter:
    """Turns the 8-bit packet index into a running frame number.

    Lost packets leave a gap in the numbers (so in the timestamps). If more than
    255 packets are missing the index alone is ambiguous: the time since the last
    packet decides how many times it wrapped. A repeated index right after a
    packet is a duplicate.
    """

    def __init__(self, fs: float):
        self.fs = float(fs)
        self.frame: int | None = None
        self._index: int | None = None
        self._arrival: float | None = None

    def advance(self, index: int, arrival: float) -> int | None:
        """The packet's frame number, or None for a duplicate."""
        if self.frame is None:
            self.frame = 0
        else:
            step = (index - self._index) % 256
            expected = (arrival - self._arrival) * self.fs
            wraps = max(0, round((expected - step) / 256))
            step += 256 * wraps
            if step == 0:
                return None
            self.frame += step
        self._index, self._arrival = index, arrival
        return self.frame
