"""The optional SNIRF group of the HDF5 output: written from each fNIRS device's ``fnirs_probe``
valid for the SNIRF validator (pysnirf2), and the setting through the controller and the command
line."""
import json
import shutil

import h5py
import numpy as np
import pytest

import src.backend.recording_controller as rc
from src import shared_clock
from src.recording_io import hdf5, open_session
from tests.test_recording_controller import StubController, StubDevice, drained
from tests.test_recording_io_xdf import PREFIX, fixed_clock  # noqa: F401 (fixture)

snirf = pytest.importorskip("snirf")  # pysnirf2 (requirements-dev.txt)

NAMES = ["frame_counter", "S1-D1 760", "S2-D3 760", "S1-D1 850", "S2-D3 850", "S1-D1 hbo", "S1-D1 hbr"]


def probe(stream="DATA"):
    channels = {name: {"source": 1 if name.startswith("S1") else 2, "detector": 1 if "D1" in name else 3,
                       "kind": "intensity", "wavelength": int(name[-3:])} for name in NAMES[1:5]}
    channels["S1-D1 hbo"] = {"source": 1, "detector": 1, "kind": "hbo"}
    channels["S1-D1 hbr"] = {"source": 1, "detector": 1, "kind": "hbr"}
    return {"stream": stream, "length_unit": "mm", "wavelengths": [760, 850],
            "sources": [{"label": "S1", "pos2d": [0.0, 1.0], "pos3d": [0.0, 1.0, 2.0]},
                        {"label": "S2", "pos2d": [1.0, 1.0], "pos3d": [1.0, 1.0, 2.0]}],
            "detectors": [{"label": f"D{i}", "pos2d": [i, 0.0], "pos3d": [i, 0.0, 1.0]} for i in (1, 2, 3)],
            "channels": channels}


class Fnirs(StubDevice):
    """A device that describes its fNIRS probe."""

    def __init__(self, name, with_probe=True):
        super().__init__(name, channels=NAMES)
        self.with_probe = with_probe
        self.get_streams()["DATA"].set_signals_info(NAMES, [{"unit": ""}] + [{"unit": "V"}] * 4 + [{"unit": "uM"}] * 2)

    def get_device_info(self):
        return {"manufacturer": "Cortivision", "model": "Spectrum C23", "serial_number": f"SN-{self.device_name}",
                **({"fnirs_probe": probe()} if self.with_probe else {})}


def recorded(folder, *devices, snirf=True):
    controller = rc.RecordingController(StubController(*devices), str(folder), "hdf5", snirf=snirf)
    assert controller.start_recording({"preset": "Lab"})
    start = shared_clock.now()
    for device in devices:
        stream = device.get_streams()["DATA"]
        for k in range(50):
            stream.data_queue.put({"timestamp": start + k * 0.1, "data": [float(k)] + [k + c for c in range(6)]})
        drained(stream)
    controller.append_marker(start + 1.0, "marker", 1, "go")
    controller.append_marker(start + 2.0, "marker", 1, "go")
    controller.append_marker(start + 3.0, "device_marker", 7, "7")
    controller.append_marker(start + 3.5, "note", 0, "moved")
    assert controller.stop_recording() and controller.complete_output()
    return folder / f"{PREFIX}.h5", start


def validate(path, tmp_path):
    copy = tmp_path / "check.snirf"  # SNIRF tools want the .snirf name
    shutil.copy(path, copy)
    result = snirf.validateSnirf(str(copy))
    fatal = [(issue.name, issue.location) for issue in result.issues if issue.severity >= 3]
    return result.is_valid(), fatal, copy


def test_the_hdf5_file_is_also_a_valid_snirf_file(tmp_path, fixed_clock):
    path, start = recorded(tmp_path / "rec", Fnirs("C23"))
    valid, fatal, copy = validate(path, tmp_path)
    assert valid and fatal == []
    with h5py.File(path, "r") as h5:
        assert h5["formatVersion"].asstr()[()] == "1.1"
        nirs = h5["nirs"]
        tags = {key: nirs["metaDataTags"][key].asstr()[()] for key in nirs["metaDataTags"]}
        assert tags["MeasurementDate"] == "2026-10-16" and tags["MeasurementTime"].startswith("12:00:00")
        assert (tags["LengthUnit"], tags["TimeUnit"], tags["SerialNumber"]) == ("mm", "s", "SN-C23")
        probe_group = nirs["probe"]
        assert probe_group["wavelengths"][:].tolist() == [760.0, 850.0]
        assert probe_group["sourcePos3D"].shape == (2, 3) and probe_group["detectorPos2D"].shape == (3, 2)
        assert probe_group["detectorLabels"].asstr()[:].tolist() == ["D1", "D2", "D3"]
        intensities = nirs["data1"]
        assert intensities["dataTimeSeries"].shape == (50, 4)  # the frame counter and Hb left out
        assert intensities["dataTimeSeries"][1].tolist() == [1.0, 2.0, 3.0, 4.0]  # row 1: [frame, 1, 2, 3…]
        assert intensities["time"][0] == pytest.approx(0.0, abs=0.01)  # seconds from the start
        first = intensities["measurementList1"]
        assert [int(first[k][()]) for k in ("sourceIndex", "detectorIndex", "wavelengthIndex", "dataType")] == [1, 1, 1, 1]
        fourth = intensities["measurementList4"]
        assert [int(fourth[k][()]) for k in ("sourceIndex", "detectorIndex", "wavelengthIndex")] == [2, 3, 2]
        assert first["dataUnit"].asstr()[()] == "V" and first["sourceIndex"].dtype == np.int32
        hemoglobin = nirs["data2"]
        assert hemoglobin["dataTimeSeries"].shape == (50, 2)
        assert [hemoglobin[f"measurementList{i}"]["dataTypeLabel"].asstr()[()] for i in (1, 2)] == ["HbO", "HbR"]
        assert int(hemoglobin["measurementList1"]["dataType"][()]) == 99999
        stims = {nirs[k]["name"].asstr()[()]: nirs[k]["data"][:] for k in nirs if k.startswith("stim")}
        assert sorted(stims) == ["7", "go"]  # markers only (not notes), one group per name
        assert stims["go"][:, 0] == pytest.approx([1.0, 2.0], abs=0.01) and stims["go"][0, 1:].tolist() == [0.0, 1.0]
    reader = open_session(copy)  # renamed to .snirf, the viewer still opens it
    assert len(reader.read("C23:DATA")) == 50
    reader.close()


def test_devices_without_a_probe_and_several_fnirs_devices(tmp_path, fixed_clock):
    path, _ = recorded(tmp_path / "two", Fnirs("C23a"), Fnirs("C23b"), Fnirs("Other", with_probe=False))
    valid, fatal, _ = validate(path, tmp_path)
    assert valid and fatal == []
    with h5py.File(path, "r") as h5:
        assert sorted(k for k in h5 if k.startswith("nirs")) == ["nirs1", "nirs2"]
        assert {h5[k]["metaDataTags"]["DeviceName"].asstr()[()] for k in ("nirs1", "nirs2")} == {"C23a", "C23b"}
        assert "streams/Other/DATA" in h5  # still in the file's own part


def test_no_snirf_group_unless_asked_or_without_fnirs(tmp_path, fixed_clock):
    path, _ = recorded(tmp_path / "off", Fnirs("C23"), snirf=False)
    with h5py.File(path, "r") as h5:
        assert "formatVersion" not in h5 and not any(k.startswith("nirs") for k in h5)
    path, _ = recorded(tmp_path / "none", Fnirs("ADC", with_probe=False))
    with h5py.File(path, "r") as h5:
        assert "formatVersion" not in h5 and "streams/ADC/DATA" in h5


def test_the_command_line_adds_it_on_request(tmp_path, fixed_clock):
    controller = rc.RecordingController(StubController(Fnirs("C23")), str(tmp_path), "xdf")
    assert controller.start_recording({"preset": "Lab"})
    stream = controller.devices_controller.devices[0].get_streams()["DATA"]
    stream.data_queue.put({"timestamp": shared_clock.now(), "data": [0.0] * 7})
    drained(stream)
    assert controller.stop_recording()
    assert hdf5.main(["--snirf", str(tmp_path / f"{PREFIX}.xdf")]) == 0
    with h5py.File(tmp_path / f"{PREFIX}.h5", "r") as h5:
        assert "nirs" in h5 and json.loads(h5.attrs["manifest"])["output_format"] == "hdf5"
