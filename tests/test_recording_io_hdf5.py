"""HDF5 output: recorded as XDF, built into recording_<ts>.h5 after Stop (checked, the XDF removed;
kept if building fails), its documented layout, reading it back as the CSV twin, the command-line
builder, and the configurations list's last recording."""
import logging

import h5py
import numpy as np
import pytest

from src.gui.services.last_session import last_session
from src.recording_io import RecordingError, open_session
from src.recording_io import hdf5
from src.recording_io.signal_recorder_hdf5 import SignalRecorderHdf5Reader, session_manifest
from tests.test_recording_controller import StubController, StubDevice
from tests.test_recording_io_xdf import PREFIX, comparable, fixed_clock, record  # noqa: F401 (fixture)


def hdf5_session(folder):
    controller = record(folder, "hdf5")
    assert [p.name for p in folder.iterdir()] == [f"{PREFIX}.xdf"]  # XDF until it is completed
    assert controller.output_needs_completion()
    seen = []
    assert controller.complete_output(seen.append)
    assert seen and seen[-1] == 1.0 and seen == sorted(seen)
    return folder / f"{PREFIX}.h5"


def test_after_stop_only_the_hdf5_file_is_left_and_reads_as_the_csv_twin(tmp_path, fixed_clock):
    record(tmp_path / "csv", "csv")
    path = hdf5_session(tmp_path / "h5")
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # the .xdf removed
    reader = open_session(path)
    assert isinstance(reader, SignalRecorderHdf5Reader)
    csv_reader = open_session(tmp_path / "csv" / f"{PREFIX}_session.json")
    session = reader.session
    assert session.format == "Signal Recorder HDF5 (v1)" and session.problems == ()
    assert session.files == (path,) and session.id == PREFIX
    assert comparable(session) == comparable(csv_reader.session)
    for stream in session.streams():
        ours, theirs = reader.read(stream.id), csv_reader.read(stream.id)
        assert ours.times.tolist() == theirs.times.tolist()
        np.testing.assert_array_equal(ours.values, theirs.values)
    window = reader.read("Berry:PPG", 10.0, 12.0)  # only the window is read from the file
    assert window.times.tolist() == [10.0, 11.0, 12.0] and window.values[:, 1].tolist() == [-10, -11, -12]
    with pytest.raises(RecordingError, match="not a signal stream"):
        reader.read("Berry:MARKERS")
    reader.close()


def test_the_documented_layout(tmp_path, fixed_clock):
    device = StubDevice("C23", channels=("S1-D1 760", "S1-D1 850"))
    device.get_streams()["DATA"].set_signals_info(["S1-D1 760", "S1-D1 850"],
                                                  [{"unit": "V", "wavelength": 760}, {"unit": "V", "wavelength": 850}])
    device.report = {"files": {"calib.txt": b"[general]\r\r\n"}}
    import src.backend.recording_controller as rc
    from tests.test_recording_controller import drained, push
    controller = rc.RecordingController(StubController(device), str(tmp_path), "hdf5")
    assert controller.start_recording({"preset": "Lab"})
    push(device.get_streams()["DATA"], 0, 40)
    drained(device.get_streams()["DATA"])
    controller.append_marker(5.0, "marker", 2, "task")
    assert controller.stop_recording() and controller.complete_output()

    with h5py.File(tmp_path / f"{PREFIX}.h5", "r") as h5:
        assert (h5.attrs["format"], h5.attrs["format_version"]) == ("signal_recorder.hdf5", 1)
        import json
        manifest = json.loads(h5.attrs["manifest"])
        assert manifest["output_format"] == "hdf5" and manifest["markers_file"] == f"{PREFIX}.h5"
        assert manifest["devices"][0]["streams"][0]["file"] == f"{PREFIX}.h5"
        group = h5["streams/C23/DATA"]
        assert list(group.attrs["channel_names"]) == ["S1-D1 760", "S1-D1 850"]
        assert list(group.attrs["units"]) == ["V", "V"] and group.attrs["sampling_rate_hz"] == 10.0
        assert json.loads(group.attrs["channel_details"])[1] == {"unit": "V", "wavelength": 850}
        assert group["time"].dtype == np.float64 and group["values"].dtype == np.float32
        assert group["values"].shape == (40, 2) and group["values"].compression == "gzip"
        assert group["time"][:3].tolist() == [0.0, 1.0, 2.0] and group["values"][1].tolist() == [1.0, -1.0]
        events = h5["events"]
        assert events["type"].asstr()[:].tolist() == ["marker"] and events["name"].asstr()[0] == "task"
        assert events["number"][:].tolist() == [2.0] and events["time"][:].tolist() == [5.0]
        assert bytes(h5[f"files/{PREFIX}_C23_calib.txt"][:]) == b"[general]\r\r\n"


def test_a_failed_build_keeps_the_xdf_file(tmp_path, fixed_clock, monkeypatch, caplog):
    controller = record(tmp_path, "hdf5")

    def disk_full(*args, **kwargs):
        raise OSError("No space left on device")

    monkeypatch.setattr(hdf5, "_write", disk_full)
    with caplog.at_level(logging.ERROR):
        assert controller.complete_output() is False
    assert [p.name for p in tmp_path.iterdir()] == [f"{PREFIX}.xdf"]  # no .h5, no .part
    assert "No space left on device" in caplog.text and f"kept as {tmp_path / (PREFIX + '.xdf')}" in caplog.text
    assert controller.complete_output() is True  # nothing left to do


def test_an_existing_hdf5_file_is_never_overwritten(tmp_path, fixed_clock):
    import src.backend.recording_controller as rc
    existing = tmp_path / f"{PREFIX}.h5"
    existing.write_bytes(b"keep")
    controller = rc.RecordingController(StubController(StubDevice("Dev")), str(tmp_path), "hdf5")
    assert controller.start_recording() is False and existing.read_bytes() == b"keep"
    with pytest.raises(hdf5.BuildError, match="already exists"):
        hdf5.build_from_xdf(tmp_path / "x.xdf", existing)


def test_the_command_line_builds_a_kept_xdf_file(tmp_path, fixed_clock, capsys):
    record(tmp_path, "xdf")
    assert hdf5.main([str(tmp_path / f"{PREFIX}.xdf")]) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == [f"{PREFIX}.h5", f"{PREFIX}.xdf"]  # the xdf is kept
    assert "Built" in capsys.readouterr().out
    assert len(open_session(tmp_path / f"{PREFIX}.h5").read("Muse_2:EEG")) == 120
    other = tmp_path / "other.xdf"
    from src.recording_io import xdf
    other.write_bytes(xdf.MAGIC + xdf.file_header({}))
    assert hdf5.main([str(other)]) == 1 and "not a Signal Recorder XDF file" in capsys.readouterr().err
    assert hdf5.main([]) == 2


def test_only_recorder_hdf5_files_are_for_this_reader(tmp_path, fixed_clock):
    path = hdf5_session(tmp_path)
    plain = tmp_path / "plain.h5"
    with h5py.File(plain, "w") as h5:
        h5["x"] = [1, 2]
    assert SignalRecorderHdf5Reader.probe(path) and not SignalRecorderHdf5Reader.probe(plain)
    with pytest.raises(RecordingError, match="not part of a recording"):
        open_session(plain)


def test_the_last_recording_of_a_configuration_can_be_an_hdf5_file(tmp_path, fixed_clock):
    path = hdf5_session(tmp_path)
    assert session_manifest(path, "Other") is None and session_manifest(path, "Lab")["output_format"] == "hdf5"
    found = last_session(tmp_path, "Lab")
    assert found is not None and found.files == 1 and found.duration_s is not None
