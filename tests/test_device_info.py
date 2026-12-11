"""Plugins' get_device_info(): the hardware facts saved in each session file."""

import asyncio

from src.plugins.devices.muse_s_athena.muse_s_athena import MuseSAthena
from src.plugins.devices.spectrum_c23.lsl_reader import LslReader
from src.plugins.devices.spectrum_c23.models import SessionDetails
from src.plugins.devices.spectrum_c23.spectrum_c23_lsl import SpectrumC23Lsl
from src.plugins.devices.spectrum_c23.spectrum_c23_sdk import SpectrumC23Sdk
from src.plugins.devices.spectrum_c23.spectrum_c23_sim import SpectrumC23Sim

C23 = {"manufacturer": "Cortivision", "model": "Spectrum C23"}


def headset_details():
    return SessionDetails(
        source_id="src-1", session_id="", device_name="Spectrum", source_type="LED",
        detector_type="SiPD", serial_number="dev_0006", no_sources=8, no_detectors=8,
        no_steps_per_frame=0, sampling_rate=10.0, hyperscan=False,
    )


def test_session_details_become_device_facts():
    assert headset_details().device_info() == {  # empty values left out
        "serial_number": "dev_0006", "hardware": "Spectrum", "source_type": "LED",
        "detector_type": "SiPD", "sources": 8, "detectors": 8, "steps_per_frame": 0,
        "hyperscan": False, "lsl_source_id": "src-1",
    }


def test_lsl_plugins_report_what_the_stream_announces():
    reader = LslReader("Stream")
    assert reader.get_device_info() == {}  # before connect
    device = SpectrumC23Lsl("L")
    assert device.get_device_info() == C23
    device.lsl_reader.session_details = headset_details()
    assert device.get_device_info()["serial_number"] == "dev_0006"


def test_sdk_plugin_falls_back_to_the_serial_it_connected_to():
    device = SpectrumC23Sdk("S")
    device.device_serial = "dev_0007"
    assert device.get_device_info() == {**C23, "serial_number": "dev_0007"}


def test_simulator_reports_its_source_file():
    device = SpectrumC23Sim("Sim")

    async def connected_info():
        assert await device.connect()
        try:
            return device.get_device_info()
        finally:
            await device.disconnect()

    info = asyncio.run(connected_info())
    assert info["model"] == "Spectrum C23 (Sim)" and info["serial_number"] == "SIM-000"
    assert info["source_file"].endswith("sim_data.csv")


def test_muse_reports_the_headset_it_found():
    device = MuseSAthena("Muse")
    assert device.get_device_info() == {"manufacturer": "Interaxon", "model": "Muse S Athena", "preset": device.preset}
    device._resolved_address = "00:55:DA:B0:00:01"
    device._resolved_device_name = "MuseS-0001"
    info = device.get_device_info()
    assert (info["address"], info["bluetooth_name"]) == ("00:55:DA:B0:00:01", "MuseS-0001")
