"""Reading recordings: what the recorder writes, the reader reads back (from any of the session's
files); sessions without a session file, cut short or with odd files; the reader registry."""
import json
from pathlib import Path

import numpy as np
import pytest

import src.backend.recording_controller as rc
import src.recording_io.registry as registry
from src.plugins.devices.base_device import DeviceStream
from src.recording_io import (
    MARKER, MARKERS, NOTE, PAUSE, SIGNALS, SLOW, STALL, SYSTEM, RecordingError, Session, SessionReader, StreamData,
    open_session, reader_class_for,
)
from src.recording_io.signal_recorder_csv import SignalRecorderCsvReader, describe, session_prefix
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


@pytest.fixture
def recorded(tmp_path, fixed_clock):
    """A session written by the recorder's RecordingController: two devices, a marker stream,
    markers, a note, a pause and an event."""
    muse = StubDevice("Muse_2", streams=("EEG", "OPTICS"), channels=("TP9", "AF7"))
    berry = StubDevice("Berry", streams=("PPG",), channels=("pleth", "ir_adc"))
    berry._streams["PPG"].set_signals_info(["pleth", "ir_adc"], [{"unit": "a.u."}, {"unit": "", "gain": 2}])
    marker_stream = berry._streams["MARKERS"] = DeviceStream("MARKERS", ["marker"], kind=DeviceStream.MARKERS)
    controller = rc.RecordingController(StubController(muse, berry), str(tmp_path))
    assert controller.start_recording({"preset": "Lab"}, marker_names={4: "stimulus"})
    for stream in [*muse.get_streams().values(), berry.get_streams()["PPG"]]:
        push(stream, 0, 120)
    marker_stream.data_queue.put({"timestamp": 50.0, "data": [4.0]})
    for stream in [*muse.get_streams().values(), *berry.get_streams().values()]:
        drained(stream)
    controller.append_marker(10.0, "marker", 1, "start")
    controller.append_marker(20.5, "note", 0, "moved, a bit")
    assert controller.pause_recording()
    assert controller.resume_recording()
    controller.append_event("stalled", "Berry/PPG")
    assert controller.stop_recording()
    return tmp_path


def test_what_the_recorder_writes_is_read_back(recorded):
    reader = open_session(recorded / f"{PREFIX}_Berry_PPG.csv")
    assert isinstance(reader, SignalRecorderCsvReader)
    session = reader.session
    assert session.id == PREFIX and session.folder == recorded and session.title == "Lab"
    assert session.format == "Signal Recorder CSV (session v1)" and session.problems == ()
    assert [d.name for d in session.devices] == ["Muse_2", "Berry"]
    assert [(s.id, s.kind) for s in session.streams(kind=None)] == [
        ("Muse_2:EEG", SIGNALS), ("Muse_2:OPTICS", SIGNALS), ("Berry:PPG", SIGNALS), ("Berry:MARKERS", MARKERS)]
    ppg = session.stream("Berry:PPG")
    assert [(c.name, c.unit) for c in ppg.channels] == [("pleth", "a.u."), ("ir_adc", "")]
    assert ppg.channels[1].details == {"unit": "", "gain": 2}
    assert (ppg.sampling_rate_hz, ppg.sample_count, ppg.first_time, ppg.last_time) == (10.0, 120, 0.0, 119.0)
    assert session.signal_keys() == ["Muse_2:EEG:TP9", "Muse_2:EEG:AF7", "Muse_2:OPTICS:TP9", "Muse_2:OPTICS:AF7",
                                     "Berry:PPG:pleth", "Berry:PPG:ir_adc"]
    assert session.devices[0].info == {"model": "Stub"}
    assert session.end_time > session.start_time and session.unix_offset is not None
    assert session.started_at.year == 2026 and session.extra["session"] == {"preset": "Lab"}
    assert {p.name for p in session.files} == {f"{PREFIX}_{name}" for name in (
        "Muse_2_EEG.csv", "Muse_2_OPTICS.csv", "Berry_PPG.csv", "markers.csv", "session.json")}

    data = reader.read("Berry:PPG")
    assert isinstance(data, StreamData) and len(data) == 120
    assert data.times.dtype == np.float64 and data.values.dtype == np.float32 and data.values.shape == (120, 2)
    assert data.times.tolist() == [float(k) for k in range(120)]
    assert data.values[:3].tolist() == [[0, 0], [1, -1], [2, -2]]
    window = reader.read("Berry:PPG", 10.0, 12.0)
    assert window.times.tolist() == [10.0, 11.0, 12.0] and window.values[:, 1].tolist() == [-10, -11, -12]


def test_events_keep_their_kind_and_group(recorded):
    session = open_session(recorded / f"{PREFIX}_session.json").session
    by_kind = {event.kind: event for event in session.events}
    assert [e.kind for e in session.events[:3]] == ["marker", "note", "device_marker"]  # by time
    assert (by_kind["marker"].category, by_kind["marker"].number, by_kind["marker"].text) == (MARKER, 1, "start")
    assert (by_kind["note"].category, by_kind["note"].text, by_kind["note"].time) == (NOTE, "moved, a bit", 20.5)
    assert (by_kind["device_marker"].category, by_kind["device_marker"].text) == (MARKER, "stimulus")
    assert {by_kind[k].category for k in ("pause", "resume", "stalled")} == {SYSTEM}
    assert by_kind["stalled"].source == "Berry:PPG" and by_kind["pause"].source == ""
    assert (by_kind["marker"].label, by_kind["marker"].describe()) == ("1 start", "Marker 1 start")
    assert (by_kind["note"].label, by_kind["note"].describe()) == ("N", "Note: moved, a bit")
    assert by_kind["pause"].label == "" and by_kind["stalled"].describe() == "Berry › PPG stopped sending"
    (pause,) = [span for span in session.spans if span.kind == PAUSE]
    (stall,) = [span for span in session.spans if span.kind == STALL]
    assert (pause.start, pause.end) == (by_kind["pause"].time, by_kind["resume"].time) and pause.source == ""
    assert (stall.start, stall.end, stall.source) == (by_kind["stalled"].time, session.end_time, "Berry:PPG")


@pytest.mark.parametrize("name", ["Muse_2_EEG.csv", "markers.csv", "session.json"])
def test_any_file_of_the_session_opens_it(recorded, name):
    assert open_session(recorded / f"{PREFIX}_{name}").session.id == PREFIX


def test_other_files_are_not_recordings(recorded, tmp_path):
    other = recorded / "notes.snirf"
    other.write_text("x")
    with pytest.raises(RecordingError, match="not part of a recording"):
        open_session(other)
    with pytest.raises(RecordingError, match="does not exist"):
        open_session(recorded / "missing.csv")
    lonely = tmp_path / "elsewhere" / "recording_20260101_000000_calib.txt"
    lonely.parent.mkdir()
    lonely.write_text("x")  # a session's name, but no CSV and no session file
    assert reader_class_for(lonely) is None
    assert session_prefix(Path("recording_20261028_112724_Berry_PPG.csv")) == "recording_20261028_112724"
    assert session_prefix(Path("recording_2026_Berry.csv")) is None


def test_a_session_file_of_another_version_is_for_another_reader(recorded):
    manifest = recorded / f"{PREFIX}_session.json"
    content = json.loads(manifest.read_text(encoding="utf-8"))
    content["format_version"] = 2
    manifest.write_text(json.dumps(content), encoding="utf-8")
    assert not SignalRecorderCsvReader.probe(recorded / f"{PREFIX}_Berry_PPG.csv")
    with pytest.raises(RecordingError):
        open_session(recorded / f"{PREFIX}_Berry_PPG.csv")


def test_without_a_session_file_the_streams_come_from_the_csv_files(recorded):
    (recorded / f"{PREFIX}_session.json").unlink()
    session = open_session(recorded / f"{PREFIX}_Muse_2_EEG.csv").session
    assert session.format == "Signal Recorder CSV (no session file)"
    assert [s.id for s in session.streams()] == ["Berry:PPG", "Muse_2:EEG", "Muse_2:OPTICS"]  # device up to the last _
    ppg = session.stream("Berry:PPG")
    assert [c.name for c in ppg.channels] == ["pleth", "ir_adc"] and ppg.sampling_rate_hz is None
    assert (ppg.first_time, ppg.last_time) == (0.0, 119.0) and session.start_time == 0.0
    assert session.unix_offset is None and session.started_at.hour == 12
    assert any("no session file" in problem for problem in session.problems)
    assert len(session.events) == 6  # the markers file is still read


def test_a_recording_not_stopped_cleanly(recorded):
    manifest = recorded / f"{PREFIX}_session.json"
    content = json.loads(manifest.read_text(encoding="utf-8"))
    content["stopped_at"] = None
    content["clock"]["at_stop"] = None
    manifest.write_text(json.dumps(content), encoding="utf-8")
    data_file = recorded / f"{PREFIX}_Berry_PPG.csv"
    with open(data_file, "a", encoding="utf-8") as handle:
        handle.write("120.0,12")  # the last row cut short
    reader = open_session(data_file)
    assert reader.session.end_time is None
    assert any("not stopped cleanly" in problem for problem in reader.session.problems)
    data = reader.read("Berry:PPG")
    assert data.times[-1] == 120.0 and data.values[-1, 0] == 12 and np.isnan(data.values[-1, 1])


def test_a_missing_stream_file_and_other_columns_are_reported(recorded):
    (recorded / f"{PREFIX}_Muse_2_OPTICS.csv").unlink()
    eeg = recorded / f"{PREFIX}_Muse_2_EEG.csv"
    eeg.write_text("timestamp,TP9,AF7,AUX\n1.0,1,2,3\n", encoding="utf-8")
    session = open_session(eeg).session
    assert [s.id for s in session.streams()] == ["Muse_2:EEG", "Berry:PPG"]
    assert [c.name for c in session.stream("Muse_2:EEG").channels] == ["TP9", "AF7", "AUX"]
    assert any("Muse_2 › OPTICS" in p and "missing" in p for p in session.problems)
    assert any("Muse_2 › EEG" in p and "differ" in p for p in session.problems)


def test_samples_are_sorted_and_rows_without_a_time_dropped(recorded):
    data_file = recorded / f"{PREFIX}_Berry_PPG.csv"
    data_file.write_text("timestamp,pleth,ir_adc\n3.0,3,30\n1.0,1,\n,9,9\n2.0,2,20\n", encoding="utf-8")
    data = open_session(data_file).read("Berry:PPG")
    assert data.times.tolist() == [1.0, 2.0, 3.0]
    assert data.values[:, 0].tolist() == [1, 2, 3] and np.isnan(data.values[0, 1])


def test_reading_reports_progress_and_keeps_the_samples(recorded, monkeypatch):
    monkeypatch.setattr("src.recording_io.signal_recorder_csv.CHUNK_VALUES", 2000)  # several chunks
    data_file = recorded / f"{PREFIX}_Berry_PPG.csv"
    rows = "".join(f"{k}.0,{k},{-k}\n" for k in range(5000))
    data_file.write_text("timestamp,pleth,ir_adc\n" + rows, encoding="utf-8")
    reader = open_session(data_file)
    fractions = []
    assert len(reader.read("Berry:PPG", progress=fractions.append)) == 5000
    assert len(fractions) > 2 and fractions == sorted(fractions) and fractions[-1] == 1.0
    data_file.unlink()  # read once: kept
    again = []
    assert len(reader.read("Berry:PPG", 0.0, 9.0, progress=again.append)) == 10 and again == [1.0]
    reader.close()
    with pytest.raises(RecordingError, match="can't be read"):
        reader.read("Berry:PPG")


def test_only_signal_streams_have_samples(recorded):
    reader = open_session(recorded / f"{PREFIX}_session.json")
    for stream_id in ("Berry:MARKERS", "Nobody:DATA"):
        with pytest.raises(RecordingError, match="not a signal stream"):
            reader.read(stream_id)


def test_bad_marker_rows_are_skipped_and_counted(recorded):
    markers = recorded / f"{PREFIX}_markers.csv"
    markers.write_text("timestamp,type,number,name\n1.0,marker,1,a\nbroken,marker,2,b\n3.0,marker,,c\n",
                       encoding="utf-8")
    session = open_session(markers).session
    assert [(e.time, e.number, e.text) for e in session.events] == [(1.0, 1.0, "a"), (3.0, None, "c")]
    assert any("1 row(s)" in problem for problem in session.problems)


def test_the_time_range_spans_streams_events_and_the_start(recorded):
    session = open_session(recorded / f"{PREFIX}_session.json").session
    low, high = session.time_range()
    assert low == 0.0  # the first sample, before the start on the shared clock
    assert high == max(session.end_time, max(e.time for e in session.events))


def test_a_new_format_is_one_more_reader(tmp_path, monkeypatch):
    """The registry asks each reader in turn; the first that recognises the file opens it."""
    class BinaryReader(SessionReader):
        FORMAT = "Some binary format"

        @classmethod
        def probe(cls, path):
            return path.suffix == ".bin"

        @property
        def session(self):
            return Session(id=self.path.stem, folder=self.path.parent, format=self.FORMAT, devices=())

        def read(self, stream_id, start=None, end=None, progress=None):
            return StreamData(np.empty(0), np.empty((0, 0), dtype=np.float32))

    monkeypatch.setattr(registry, "READERS", [BinaryReader, *registry.READERS])
    recording = tmp_path / "session.bin"
    recording.write_bytes(b"\0")
    reader = open_session(recording)
    assert isinstance(reader, BinaryReader) and reader.session.format == "Some binary format"


@pytest.mark.parametrize("kind, number, name, expected", [
    ("marker", 3, "stimulus", ("3 stimulus", "Marker 3 stimulus", "")),
    ("device_marker", 7.0, "7", ("7", "Device marker 7", "")),
    ("note", 0, "moved", ("N", "Note: moved", "")),
    ("experiment_started", 0, "bh", ("Experiment", "Experiment started: bh", "")),
    ("pause", 0, "", ("", "Paused", "")),
    ("rate_low", 39, "C23/DATA", ("", "C23 › DATA slow (39 % of its rate)", "C23:DATA")),
    ("recovered", 0, "C23/DATA", ("", "C23 › DATA sends again", "C23:DATA")),
    ("reconnect", 2, "C23: soft restore", ("Reconnect 2", "Reconnect attempt 2: C23: soft restore", "")),
    ("reconnect_gave_up", 0, "C23", ("Gave up", "Reconnecting gave up: C23", "")),
    ("something_new", None, "x", ("something_new", "something_new: x", "")),
])
def test_each_event_gets_a_label_and_a_description(kind, number, name, expected):
    assert describe(kind, number, name) == expected


def test_spans_pair_starts_and_ends_per_stream(tmp_path):
    from tests.recordings import START, write_session
    path = write_session(tmp_path, seconds=60.0, events=[
        (1.0, "rate_low", 40, "C23/DATA"), (2.0, "stalled", 0, "Berry/PPG"), (3.0, "rate_low", 30, "Berry/PPG"),
        (4.0, "rate_ok", 100, "C23/DATA"), (5.0, "recovered", 0, "Berry/PPG"), (6.0, "pause", 0, ""),
        (7.0, "resume", 0, ""), (8.0, "recovered", 0, "C23/DATA"), (9.0, "pause", 0, ""),
    ])
    spans = [(s.start - START, s.end - START, s.kind, s.source) for s in open_session(path).session.spans]
    assert spans == [
        (1.0, 4.0, SLOW, "C23:DATA"), (2.0, 5.0, STALL, "Berry:PPG"), (3.0, 60.0, SLOW, "Berry:PPG"),
        (6.0, 7.0, PAUSE, ""), (9.0, 60.0, PAUSE, ""),  # still open at the end; a lone recovered: nothing
    ]
    pauses = [e for e in open_session(path).session.events if e.kind == "pause"]
    assert [e.category for e in pauses] == [SYSTEM, SYSTEM]
