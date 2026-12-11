"""Reading XDF files: the recorder's (read back as the same session as its CSV twin), files not
closed or damaged, XDF files of other programs, and the configurations list's last recording."""
from pathlib import Path

import numpy as np
import pytest

import src.backend.recording_controller as rc
from src.gui.services.last_session import last_session
from src.plugins.devices.base_device import DeviceStream
from src.recording_io import MARKER, SYSTEM, RecordingError, open_session
from src.recording_io import xdf
from src.recording_io.signal_recorder_xdf import SignalRecorderXdfReader, session_manifest
from tests.test_recording_controller import StubController, StubDevice, drained, push

PREFIX = "recording_20261016_120000"


@pytest.fixture
def fixed_clock(monkeypatch):
    class FixedDatetime(rc.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 16, 12, 0, 0)

    monkeypatch.setattr(rc, "datetime", FixedDatetime)
    return PREFIX


def record(folder: Path, output_format: str, stop: bool = True):
    """The same session as tests/test_recording_io.py's ``recorded``, in ``output_format``."""
    muse = StubDevice("Muse_2", streams=("EEG", "OPTICS"), channels=("TP9", "AF7"))
    berry = StubDevice("Berry", streams=("PPG",), channels=("pleth", "ir_adc"))
    berry._streams["PPG"].set_signals_info(["pleth", "ir_adc"], [{"unit": "a.u."}, {"unit": "", "gain": 2}])
    marker_stream = berry._streams["MARKERS"] = DeviceStream("MARKERS", ["marker"], kind=DeviceStream.MARKERS)
    controller = rc.RecordingController(StubController(muse, berry), str(folder), output_format)
    assert controller.start_recording({"preset": "Lab"}, marker_names={4: "stimulus"})
    for stream in [*muse.get_streams().values(), berry.get_streams()["PPG"]]:
        push(stream, 0, 120)
    marker_stream.data_queue.put({"timestamp": 50.0, "data": [4.0]})
    for stream in [*muse.get_streams().values(), *berry.get_streams().values()]:
        drained(stream)
    controller.append_marker(10.0, "marker", 1, "start")
    controller.append_marker(20.5, "note", 0, "moved, a bit")
    assert controller.pause_recording() and controller.resume_recording()
    controller.append_event("stalled", "Berry/PPG")
    if stop:
        assert controller.stop_recording()
    return controller


def comparable(session):
    """What should not depend on the format."""
    return (
        session.title, [(d.name, d.plugin, d.info) for d in session.devices],
        [(s.id, s.kind, s.channels, s.sampling_rate_hz, s.sample_count, s.first_time, s.last_time)
         for s in session.streams(kind=None)],
        # Automatic events are stamped when they happen (the twins are two recordings).
        [(e.time if e.category != SYSTEM else None, e.category, e.kind, e.number, e.text, e.source, e.label)
         for e in session.events],
        [(s.kind, s.source) for s in session.spans], session.started_at,
    )


def test_an_xdf_session_reads_back_as_its_csv_twin(tmp_path, fixed_clock):
    record(tmp_path / "csv", "csv")
    record(tmp_path / "xdf", "xdf")
    csv_reader = open_session(tmp_path / "csv" / f"{PREFIX}_session.json")
    reader = open_session(tmp_path / "xdf" / f"{PREFIX}.xdf")
    assert isinstance(reader, SignalRecorderXdfReader)
    session = reader.session
    assert session.id == PREFIX and session.files == (tmp_path / "xdf" / f"{PREFIX}.xdf",)
    assert session.format == "Signal Recorder XDF (session v1)" and session.problems == ()
    assert comparable(session) == comparable(csv_reader.session)
    assert session.end_time > session.start_time and session.unix_offset is not None
    for stream in session.streams():
        ours, theirs = reader.read(stream.id), csv_reader.read(stream.id)
        assert ours.times.tolist() == theirs.times.tolist()
        np.testing.assert_array_equal(ours.values, theirs.values)
        assert ours.values.dtype == np.float32
    window = reader.read("Berry:PPG", 10.0, 12.0)
    assert window.times.tolist() == [10.0, 11.0, 12.0] and window.values[:, 1].tolist() == [-10, -11, -12]
    with pytest.raises(RecordingError, match="not a signal stream"):
        reader.read("Berry:MARKERS")


def test_reading_reports_progress(tmp_path, fixed_clock):
    record(tmp_path, "xdf")
    reader = open_session(tmp_path / f"{PREFIX}.xdf")
    seen = []
    reader.read("Muse_2:EEG", progress=seen.append)
    assert seen and seen[-1] == 1.0 and seen == sorted(seen)


def test_an_xdf_file_not_closed(tmp_path, fixed_clock):
    controller = record(tmp_path, "xdf", stop=False)
    path = tmp_path / f"{PREFIX}.xdf"
    try:
        whole = path.read_bytes()
    finally:
        controller.stop_recording()
    path.write_bytes(whole)  # as it was before Stop: no footers, the start's session details only
    session = open_session(path).session
    assert any("not stopped cleanly" in problem for problem in session.problems)
    assert len(open_session(path).read("Muse_2:EEG")) == 120

    path.write_bytes(whole[:-5])  # its writer died in the middle of a chunk
    reader = open_session(path)
    assert any("ends in the middle of a chunk" in problem for problem in reader.session.problems)
    assert reader.session.devices  # the rest is there


def test_a_damaged_part_is_skipped_to_the_next_boundary(tmp_path):
    header = xdf.info_element({"name": "Dev:DATA", "type": "signals", "channel_count": 1, "nominal_srate": "1.0",
                               "channel_format": "float32"})
    good = xdf.numeric_samples(1, np.array([1.0, 2.0]), np.array([[1.0], [2.0]]), "float32")
    damaged = b"\x07" + b"\xff" * 30  # not a chunk
    after = xdf.numeric_samples(1, np.array([5.0]), np.array([[5.0]]), "float32")
    path = tmp_path / "other.xdf"
    path.write_bytes(xdf.MAGIC + xdf.file_header({}) + xdf.stream_header(1, header) + good + damaged
                     + xdf.boundary() + after)
    reader = open_session(path)
    assert reader.session.problems == ("A damaged part of the file was skipped.",)
    (stream,) = reader.session.streams()  # another program's file: a device per stream ("Dev_DATA")
    data = reader.read(stream.id)
    assert data.times.tolist() == [1.0, 2.0, 5.0]


def test_an_xdf_file_of_another_program(tmp_path):
    """No session details: a device per numeric stream, markers from string Markers streams; samples
    without a time stamp follow the previous one at the nominal rate."""
    eeg = xdf.info_element({"name": "Muse EEG", "type": "EEG", "channel_count": 2, "nominal_srate": "4.0",
                            "channel_format": "int16"}, _channels(["TP9", "AF7"], "microvolts"))
    markers = xdf.info_element({"name": "PsychoPy", "type": "Markers", "channel_count": 1, "nominal_srate": "0",
                                "channel_format": "string"})
    # A chunk as LabRecorder may write it: the first sample with its time stamp, the rest without.
    content = (b"\x01\x00\x00\x00" + xdf.varlen(3) + b"\x08" + np.float64(10.0).tobytes() + np.int16([1, 2]).tobytes()
               + b"\x00" + np.int16([3, 4]).tobytes() + b"\x00" + np.int16([5, 6]).tobytes())
    path = tmp_path / "labrecorder.xdf"
    path.write_bytes(xdf.MAGIC + xdf.file_header({}) + xdf.stream_header(1, eeg) + xdf.stream_header(2, markers)
                     + xdf.chunk(xdf.SAMPLES, content) + xdf.string_samples(2, [10.2], [["stimulus 1"]])
                     + xdf.stream_footer(1, 10.0, 10.5, 3))
    reader = open_session(path)
    session = reader.session
    assert session.format == "XDF" and session.title == "" and session.problems == ()
    (stream,) = session.streams()
    assert stream.id == "Muse EEG:EEG" and [(c.name, c.unit) for c in stream.channels] == [
        ("TP9", "microvolts"), ("AF7", "microvolts")]
    assert (stream.sampling_rate_hz, stream.sample_count, stream.first_time) == (4.0, 3, 10.0)
    data = reader.read(stream.id)
    assert data.times.tolist() == [10.0, 10.25, 10.5] and data.values.tolist() == [[1, 2], [3, 4], [5, 6]]
    (event,) = session.events
    assert (event.category, event.text, event.label, event.time) == (MARKER, "stimulus 1", "stimulus 1", 10.2)


def _channels(labels, unit):
    import xml.etree.ElementTree as ET
    desc = ET.Element("desc")
    channels = ET.SubElement(desc, "channels")
    for label in labels:
        channel = ET.SubElement(channels, "channel")
        ET.SubElement(channel, "label").text = label
        ET.SubElement(channel, "unit").text = unit
    return desc


def test_only_xdf_files_are_for_this_reader(tmp_path, fixed_clock):
    record(tmp_path, "xdf")
    other = tmp_path / "notes.xdf"
    other.write_text("not really")
    assert SignalRecorderXdfReader.probe(tmp_path / f"{PREFIX}.xdf")
    assert not SignalRecorderXdfReader.probe(other)
    with pytest.raises(RecordingError, match="not part of a recording"):
        open_session(other)


def test_the_last_recording_of_a_configuration_can_be_an_xdf_file(tmp_path, fixed_clock):
    record(tmp_path, "xdf")
    assert session_manifest(tmp_path / f"{PREFIX}.xdf", "Other") is None  # another configuration's
    assert session_manifest(tmp_path / f"{PREFIX}.xdf", "Lab")["stopped_at"] is not None
    found = last_session(tmp_path, "Lab")
    assert found is not None and found.files == 1 and found.duration_s is not None
    assert found.started_at.year == 2026 and last_session(tmp_path, "Other") is None
