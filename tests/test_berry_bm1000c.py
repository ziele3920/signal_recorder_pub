"""Berry BM1000C without an oximeter: protocol v1.5, choosing the device, and the
Bluetooth flow against a fake bleak client that sends like the real one."""

import asyncio
import math
import time
from types import SimpleNamespace

import numpy as np
import pytest

from src.plugins.devices.address_lock import AddressLock
from src.plugins.devices.berry_bm1000c import berry_bm1000c as plugin
from src.plugins.devices.berry_bm1000c import protocol as berry

# The examples of the protocol document (their checksums are the device's).
SOFTWARE_VERSION = bytes.fromhex("ffaa5356312e30342e30302e333600000000003a")
HARDWARE_VERSION = bytes.fromhex("ffaa4856322e30000000000000000000000000d7")


def packet(index, *, status=0, spo2=97, spo2_real=96, pulse=72, pulse_real=73, rr=160, pi=25, pi_real=24,
           pleth=55, adc=-123456, battery=88, rate=200):
    body = (bytes([0xFF, 0xAA, index % 256, status, spo2, spo2_real, pulse, pulse_real])
            + rr.to_bytes(2, "little") + bytes([pi, pi_real, pleth])
            + adc.to_bytes(4, "little", signed=True) + bytes([battery, rate]))
    return body + bytes([sum(body) % 256])


# --- protocol -----------------------------------------------------------------------------

def test_version_packets_of_the_document():
    assert berry.parse_version(SOFTWARE_VERSION) == ("software", "V1.04.00.36")
    assert berry.parse_version(HARDWARE_VERSION) == ("hardware", "V2.0")
    assert berry.parse_packet(SOFTWARE_VERSION) is None  # not samples
    assert berry.parse_version(packet(0x53, status=0x56)) is None  # a data packet that looks alike


def test_a_data_packet_and_its_missing_values():
    p = berry.parse_packet(packet(7, status=berry.PULSE_BEAT, adc=-123456, rr=160))
    assert (p.index, p.status, p.spo2, p.pulse_rate, p.pleth, p.battery, p.packet_rate) == (7, 8, 97, 72, 55, 88, 200)
    assert p.ir_adc == -123456  # signed int32 since v1.5
    assert p.rr_interval_ms == 800.0  # 160 samples x 5 ms
    missing = berry.parse_packet(packet(8, spo2=127, spo2_real=127, pulse=255, pulse_real=255, rr=0, pi=0,
                                        pi_real=0, pleth=0))
    assert all(math.isnan(v) for v in (missing.spo2, missing.spo2_real, missing.pulse_rate, missing.pulse_rate_real,
                                         missing.rr_interval_ms, missing.perfusion_index,
                                         missing.perfusion_index_real, missing.pleth))
    broken = bytearray(packet(9))
    broken[19] ^= 0xFF
    assert berry.parse_packet(bytes(broken)) is None


def test_notifications_are_cut_into_packets():
    splitter = berry.PacketSplitter()
    a, b, c = packet(1), packet(2), packet(3)
    assert splitter.feed(a + b) == [a, b]  # two in one notification
    assert splitter.feed(c[:7]) == [] and splitter.feed(c[7:]) == [c]  # split across two
    corrupt = bytearray(packet(4))
    corrupt[10] ^= 0x55  # its checksum no longer fits
    assert splitter.feed(b"\x01\xff" + bytes(corrupt) + packet(5)) == [packet(5)]


def test_the_packet_index_becomes_a_running_frame_number():
    frames = berry.FrameCounter(fs=200)
    assert [frames.advance(i % 256, i / 200) for i in range(254, 259)] == [0, 1, 2, 3, 4]  # wraps
    assert frames.advance(5, 261 / 200) == 7  # packets 3 and 4 lost
    assert frames.advance(5, 261 / 200) is None  # duplicate
    # 3 s of silence (600 packets): the index alone can't tell how often it wrapped.
    assert frames.advance((5 + 600) % 256, 261 / 200 + 3.0) == 607


# --- choosing the oximeter -----------------------------------------------------------------------

@pytest.mark.parametrize("wanted, address, name, expected", [
    ("00:A0:50:19:B2:2F", "00:A0:50:19:B2:2F", "", True),
    ("00a05019b22f", "00:A0:50:19:B2:2F", "", True),
    ("B22F", "00:A0:50:19:B2:2F", "", True),
    ("b2:2f", "00:A0:50:19:B2:2F", "", True),
    ("1234", "00:A0:50:19:B2:2F", "BerryMed 1234", True),
    ("berrymed", "00:A0:50:19:B2:2F", "BerryMed 1234", True),
    ("B22E", "00:A0:50:19:B2:2F", "BerryMed", False),
    ("", "00:A0:50:19:B2:2F", "BerryMed", False),
])
def test_the_device_setting(wanted, address, name, expected):
    assert plugin.matches_device(wanted, address, name) is expected


def fake_scan(monkeypatch, devices):
    """devices: (address, name, rssi, is_berry_service)."""
    found = {
        address: (SimpleNamespace(address=address, name=name),
                  SimpleNamespace(local_name=name, rssi=rssi,
                                  service_uuids=[berry.COMM_SERVICE.upper()] if service else []))
        for address, name, rssi, service in devices
    }

    class Scanner:
        @staticmethod
        async def discover(timeout, return_adv):
            assert return_adv
            return found

    monkeypatch.setattr(plugin, "BleakScanner", Scanner)


NEAR, FAR, OTHER = "00:A0:50:00:00:01", "00:A0:50:00:00:02", "11:22:33:44:55:66"


def chosen(**settings):
    device = plugin.BerryBM1000C("B", **settings)
    try:
        asyncio.run(device._find())
        return device._address
    finally:
        if device._lock:
            device._lock.release()


def test_the_closest_berry_is_chosen(monkeypatch):
    fake_scan(monkeypatch, [(FAR, "BerryMed", -80, True), (NEAR, "", -45, True), (OTHER, "Phone", -30, False)])
    assert chosen() == NEAR  # strongest signal; the phone is no oximeter
    assert chosen(device="0002") == FAR  # the setting wins over the distance


def test_an_oximeter_used_by_another_row_is_skipped(monkeypatch):
    fake_scan(monkeypatch, [(FAR, "BerryMed", -80, True), (NEAR, "BerryMed", -45, True)])
    other_row = AddressLock("berry", NEAR)
    assert other_row.acquire()
    try:
        assert chosen() == FAR
        with pytest.raises(RuntimeError, match="used by another device row"):
            chosen(device=NEAR)
    finally:
        other_row.release()


def test_nothing_found_says_what_to_check(monkeypatch):
    fake_scan(monkeypatch, [(OTHER, "Phone", -30, False)])
    with pytest.raises(RuntimeError, match="the closest Berry oximeter was not found within 10 s. Is it switched on"):
        chosen()
    with pytest.raises(RuntimeError, match="'B22F' was not found"):
        chosen(device="B22F")


# --- the Bluetooth flow ---------------------------------------------------------------------------

class FakeClient:
    """A BM1000C: 200 packets/s in bursts, version packets on request."""

    instances = []

    def __init__(self, target, disconnected_callback=None, timeout=30.0):
        self.target = target
        self.commands = []
        self.is_connected = False
        self.callback = None
        self.index = 0
        self.lost = set()
        self.rate = 200
        self._task = None
        FakeClient.instances.append(self)

    async def connect(self):
        self.is_connected = True

    async def disconnect(self):
        self.is_connected = False
        if self._task:
            self._task.cancel()

    async def start_notify(self, characteristic, callback):
        assert characteristic == berry.SEND_CHARACTERISTIC
        self.callback = callback
        self._task = asyncio.get_running_loop().create_task(self._send())

    async def write_gatt_char(self, characteristic, data, response=None):
        assert characteristic == berry.RECEIVE_CHARACTERISTIC and response is False
        self.commands.append(data[0])
        if data[0] == berry.GET_SOFTWARE_VERSION:
            self.callback(None, bytearray(SOFTWARE_VERSION))
        elif data[0] == berry.GET_HARDWARE_VERSION:
            self.callback(None, bytearray(HARDWARE_VERSION))

    async def _send(self):
        # Every connection event (~20 ms) brings the packets due at 200 per second.
        started, sent = time.perf_counter(), 0
        while self.is_connected:
            due = int((time.perf_counter() - started) * 200)
            for _ in range(due - sent):
                if self.index not in self.lost:
                    spo2 = 127 if self.index % 10 == 0 else 97  # now and then no value
                    self.callback(None, bytearray(packet(self.index, spo2=spo2, rate=self.rate)))
                self.index += 1
            sent = due
            await asyncio.sleep(0.02)


@pytest.fixture
def oximeter(monkeypatch):
    fake_scan(monkeypatch, [(NEAR, "BerryMed", -50, True)])
    FakeClient.instances = []
    monkeypatch.setattr(plugin, "BleakClient", FakeClient)


def taken(stream):
    queue = stream.get_data_queue()
    items = [queue.get_nowait() for _ in range(queue.qsize())]
    return np.array([item["timestamp"] for item in items]), np.array([item["data"] for item in items])


def test_reading_from_the_oximeter(oximeter, caplog):
    device = plugin.BerryBM1000C("B", adc_waveform="original")

    async def session():
        assert await device.connect()
        client = FakeClient.instances[-1]
        client.lost = {client.index + 40, client.index + 41, client.index + 42}
        client.rate = 100  # the device does not do what was set
        assert await device.start_data_reading()
        await asyncio.sleep(0.6)
        assert await device.stop_data_reading()
        info = device.get_device_info()
        assert await device.disconnect()
        return client, info

    client, info = asyncio.run(session())
    assert client.commands[:4] == [berry.GET_SOFTWARE_VERSION, berry.GET_HARDWARE_VERSION,
                                   berry.ADC_ORIGINAL, berry.RATE_COMMANDS[200]]
    assert (info["address"], info["bluetooth_name"], info["rssi_dbm"]) == (NEAR, "BerryMed", -50)
    assert (info["software_version"], info["hardware_version"]) == ("V1.04.00.36", "V2.0")

    times, ppg = taken(device.ppg)
    assert len(times) > 50 and ppg[0].tolist() == [55.0, -123456.0]
    # 1/200 s apart, never backwards. (The first burst's packets share their arrival
    # time, and a burst arriving faster than all before moves the anchor a little.)
    steps = np.diff(times) * 200
    assert steps.min() >= 0 and np.mean(np.abs(steps - 1) < 0.01) > 0.9
    assert sum(steps > 2) == 1 and 3 <= steps.max() <= 4.01  # the gap of the 3 lost packets
    vitals_times, vitals = taken(device.vitals)
    assert np.array_equal(vitals_times, times)
    spo2, rr, status, battery = vitals[:, 0], vitals[:, 4], vitals[:, 7], vitals[:, 8]
    assert np.isnan(spo2).any() and set(spo2[~np.isnan(spo2)]) == {97.0}  # 127 -> NaN
    assert set(rr) == {800.0} and set(status) == {0.0} and set(battery) == {88.0}
    assert device.ppg.get_sample_count() == len(times)
    assert caplog.text.count("The oximeter sends at 100 Hz, not the 200 Hz set") == 1
    assert device.get_battery() == {"percent": 88.0}  # byte 17 of every packet
    claim = AddressLock("berry", NEAR)
    assert claim.acquire()  # released at disconnect
    claim.release()


def test_a_restore_reconnects_and_timestamps_go_on(oximeter):
    device = plugin.BerryBM1000C("B", streams=["PPG"])
    assert device.vitals is None

    async def session():
        assert await device.connect()
        assert await device.start_data_reading()
        await asyncio.sleep(0.3)
        before = taken(device.ppg)[0]
        assert await device.restore_connection()  # a new connection: the index starts again
        assert device.test_connection() and len(FakeClient.instances) == 2
        await asyncio.sleep(0.3)
        after = taken(device.ppg)[0]
        await device.disconnect()
        return before, after

    before, after = asyncio.run(session())
    assert len(after) > 20 and after[0] > before[-1]  # later, not glued to the old timeline
    assert np.all(np.diff(after) > 0)


def test_settings():
    assert plugin.BerryBM1000C.validate_config({"sampling_rate": 150}) == ["sampling_rate must be one of 1, 50, 100, 200 Hz"]
    assert plugin.BerryBM1000C.validate_config({"adc_waveform": "raw"}) == ["adc_waveform must be one of filtered, original"]
    assert plugin.BerryBM1000C.validate_config({"scan_timeout_s": 0}) == ["scan_timeout_s must be positive"]
    assert plugin.BerryBM1000C.validate_config({"sampling_rate": 1, "device": "B22F"}) == []
    assert plugin.BerryBM1000C.call_timeouts({"scan_timeout_s": 40.0})["connect"] >= 40 + 30
    with pytest.raises(ValueError, match="Select at least one of PPG, VITALS"):
        plugin.BerryBM1000C("B", streams=[])
