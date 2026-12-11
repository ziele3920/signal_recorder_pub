"""RecordingController: one CSV per (device, stream), pause, preview, markers, session file, file guard;
and the whole session in one XDF file (checked with pyxdf, the reference reader)."""

import base64
import csv
import json
import time

import numpy as np
import pytest

import src.backend.recording_controller as rc
import src.backend.session_writers as session_writers
from src.plugins.devices.base_device import DeviceStream, SampleBlock
from tests.helpers import read_csv, wait_until


class StubDevice:
    def __init__(self, name, streams=("DATA",), channels=("x", "y")):
        self.device_name = name
        self._streams = {s: DeviceStream(s, list(channels), sampling_rate=10.0) for s in streams}
        self.requires_calibration = False
        self.report = None

    def get_streams(self):
        return self._streams

    # Read for the session file:
    def get_device_info(self):
        return {"model": "Stub"}

    def get_calibration_report(self):
        return self.report

    def is_calibrated(self):
        return True


class StubController:
    def __init__(self, *devices):
        self.devices = list(devices)

    def get_reading_devices(self):
        return self.devices


def push(stream, first, count):
    for k in range(first, first + count):
        stream.data_queue.put({"timestamp": float(k), "data": [float(k), float(-k)]})


def push_block(stream, first, count):
    k = [float(i) for i in range(first, first + count)]
    stream.put_samples(k, [[i, -i] for i in k])


def drained(stream):
    """Wait until the recording thread took every queued sample (and handled it)."""
    assert wait_until(stream.data_queue.empty, timeout=5)
    time.sleep(0.1)


@pytest.fixture
def fixed_clock(monkeypatch):
    """Freeze the session timestamp used in file names."""
    class FixedDatetime(rc.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 16, 12, 0, 0)

    monkeypatch.setattr(rc, "datetime", FixedDatetime)
    return "recording_20261016_120000"


def test_one_csv_per_stream_with_header_and_all_rows(tmp_path, fixed_clock):
    muse = StubDevice("Muse", streams=("EEG", "OPTICS"))
    sim = StubDevice("Sim")
    controller = rc.RecordingController(StubController(muse, sim), str(tmp_path))
    assert controller.start_recording()
    for stream in [*muse.get_streams().values(), *sim.get_streams().values()]:
        push(stream, 0, 250)  # more than one write buffer
    for stream in [*muse.get_streams().values(), *sim.get_streams().values()]:
        drained(stream)
    assert controller.stop_recording()

    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == [f"{fixed_clock}_{n}.csv" for n in ("Muse_EEG", "Muse_OPTICS", "Sim_DATA", "markers")] + [
        f"{fixed_clock}_session.json"
    ]
    header, rows = read_csv(tmp_path / f"{fixed_clock}_Muse_EEG.csv")
    assert header == ["timestamp", "x", "y"]
    assert rows == [[float(k), float(k), float(-k)] for k in range(250)]


@pytest.mark.parametrize("put", [push, push_block], ids=["samples", "blocks"])
def test_pause_skips_writing_but_not_preview(tmp_path, fixed_clock, put):
    device = StubDevice("Dev")
    stream = device.get_streams()["DATA"]
    controller = rc.RecordingController(StubController(device), str(tmp_path))
    previews = []
    controller.set_preview_callback(lambda dev, name, rows: previews.extend(r[0] for r in rows))
    controller.preview_batch_size = 1

    assert controller.start_recording()
    put(stream, 0, 10)
    drained(stream)
    assert controller.pause_recording() and controller.is_paused()
    put(stream, 10, 10)
    drained(stream)
    assert controller.resume_recording() and not controller.is_paused()
    put(stream, 20, 10)
    drained(stream)
    controller.stop_recording()

    _, rows = read_csv(tmp_path / f"{fixed_clock}_Dev_DATA.csv")
    assert [row[0] for row in rows] == [float(k) for k in [*range(10), *range(20, 30)]]
    assert previews == [float(k) for k in range(30)]


def test_blocks_and_single_samples_are_written_in_order(tmp_path, fixed_clock):
    device = StubDevice("Dev")
    stream = device.get_streams()["DATA"]
    controller = rc.RecordingController(StubController(device), str(tmp_path))
    previews = []
    controller.set_preview_callback(lambda dev, name, rows: previews.extend(np.asarray(rows).tolist()))
    assert controller.start_recording()
    push(stream, 0, 10)
    push_block(stream, 10, 2500)  # one queue item, several write buffers
    push(stream, 2510, 5)
    push_block(stream, 2515, 1)
    drained(stream)
    assert controller.stop_recording()

    expected = [[float(k), float(k), float(-k)] for k in range(2516)]
    _, rows = read_csv(tmp_path / f"{fixed_clock}_Dev_DATA.csv")
    assert rows == expected
    assert previews == expected


def test_rows_received_before_a_pause_are_kept_when_stopping_paused(tmp_path, fixed_clock):
    device = StubDevice("Dev")
    stream = device.get_streams()["DATA"]
    controller = rc.RecordingController(StubController(device), str(tmp_path))
    assert controller.start_recording()
    push(stream, 0, 10)  # fewer than one write buffer
    drained(stream)
    assert controller.pause_recording()
    push(stream, 10, 10)
    drained(stream)
    assert controller.stop_recording()

    _, rows = read_csv(tmp_path / f"{fixed_clock}_Dev_DATA.csv")
    assert [row[0] for row in rows] == [float(k) for k in range(10)]


def markers(tmp_path, fixed_clock):
    with open(tmp_path / f"{fixed_clock}_markers.csv", newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))[1:]


def manifest(tmp_path, fixed_clock):
    return json.loads((tmp_path / f"{fixed_clock}_session.json").read_text(encoding="utf-8"))


def test_session_file_is_written_at_start_and_completed_at_stop(tmp_path, fixed_clock):
    device = StubDevice("Dev", streams=("A", "B"))
    a, b = device.get_streams()["A"], device.get_streams()["B"]
    controller = rc.RecordingController(StubController(device), str(tmp_path))
    assert controller.start_recording({"preset": "Lab"})

    started = manifest(tmp_path, fixed_clock)  # already there while recording
    assert started["format"] == "signal_recorder.session" and started["format_version"] == 1
    assert started["session"] == {"preset": "Lab"}
    assert started["started_at"].startswith("2026-10-16T12:00:00")
    assert started["stopped_at"] is None and started["clock"]["at_stop"] is None
    assert started["markers_file"] == f"{fixed_clock}_markers.csv"
    (entry,) = started["devices"]
    assert [(s["name"], s["file"], s["sampling_rate_hz"]) for s in entry["streams"]] == [
        ("A", f"{fixed_clock}_Dev_A.csv", 10.0), ("B", f"{fixed_clock}_Dev_B.csv", 10.0),
    ]
    assert entry["streams"][0]["channels"] == [{"name": "x"}, {"name": "y"}]

    push(a, 0, 30)
    drained(a)
    assert controller.pause_recording()
    time.sleep(0.3)
    assert controller.resume_recording()
    push(a, 30, 20)
    drained(a)
    assert controller.stop_recording()

    done = manifest(tmp_path, fixed_clock)
    assert done["stopped_at"] is not None and done["duration_s"] > 0
    assert 0.25 < done["paused_s"] < 1.0
    at_start, at_stop = done["clock"]["at_start"], done["clock"]["at_stop"]
    assert at_stop["shared"] - at_start["shared"] > 0.25
    assert abs((at_stop["shared"] - at_start["shared"]) - (at_stop["unix"] - at_start["unix"])) < 0.05
    stream_a, stream_b = done["devices"][0]["streams"]
    assert (stream_a["rows_written"], stream_a["first_timestamp"], stream_a["last_timestamp"]) == (50, 0.0, 49.0)
    assert (stream_b["rows_written"], stream_b["first_timestamp"]) == (0, None)
    assert [row[1:] for row in markers(tmp_path, fixed_clock)] == [["pause", "0", ""], ["resume", "0", ""]]
    assert list(tmp_path.glob("*.tmp")) == []


def test_events_are_stamped_on_the_shared_clock(tmp_path, fixed_clock):
    controller = rc.RecordingController(StubController(StubDevice("Dev")), str(tmp_path))
    controller.append_event("stalled", "Dev/DATA")  # not recording: ignored
    assert controller.start_recording()
    before = rc.shared_clock.now()
    controller.append_event("stalled", "Dev/DATA")
    controller.append_event("reconnect", "Dev: soft restore", 2)
    after = rc.shared_clock.now()
    controller.stop_recording()

    rows = markers(tmp_path, fixed_clock)
    assert [row[1:] for row in rows] == [["stalled", "0", "Dev/DATA"], ["reconnect", "2", "Dev: soft restore"]]
    assert all(before <= float(row[0]) <= after for row in rows)


def test_rows_reach_the_file_within_a_second(tmp_path, fixed_clock):
    device = StubDevice("Dev")
    stream = device.get_streams()["DATA"]
    controller = rc.RecordingController(StubController(device), str(tmp_path))
    assert controller.start_recording()
    push(stream, 0, 5)  # far fewer rows than a write buffer
    data = tmp_path / f"{fixed_clock}_Dev_DATA.csv"
    assert wait_until(lambda: len(read_csv(data)[1]) == 5, timeout=2.5)  # still recording
    controller.stop_recording()


def test_device_markers_go_to_the_markers_csv(tmp_path, fixed_clock):
    device = StubDevice("Dev")
    marker_stream = device._streams["MARKERS"] = DeviceStream("MARKERS", ["marker"], kind=DeviceStream.MARKERS)
    controller = rc.RecordingController(StubController(device), str(tmp_path))
    reported = []
    controller.set_marker_callback(lambda *marker: reported.append(marker))

    def put(timestamp, number):
        marker_stream.data_queue.put({"timestamp": timestamp, "data": [float(number)]})

    assert controller.start_recording(marker_names={3: "stimulus", 5: "rest"})
    put(10.0, 3)
    drained(marker_stream)
    assert controller.pause_recording()
    put(11.0, 7)  # kept during a pause, like a button marker
    drained(marker_stream)
    assert controller.resume_recording()
    controller.append_marker(11.5, "marker", 1, "clicked")
    drained(marker_stream)
    put(12.0, 5)
    assert controller.stop_recording()  # a marker still queued at stop is written too

    # No CSV of its own: its markers are in the markers CSV.
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        f"{fixed_clock}_Dev_DATA.csv", f"{fixed_clock}_markers.csv", f"{fixed_clock}_session.json"]
    rows = markers(tmp_path, fixed_clock)
    assert [row[1:] for row in rows] == [
        ["device_marker", "3", "stimulus"], ["pause", "0", ""], ["device_marker", "7", "7"],
        ["resume", "0", ""], ["marker", "1", "clicked"], ["device_marker", "5", "rest"],
    ]
    assert [float(row[0]) for row in rows if row[1] == "device_marker"] == [10.0, 11.0, 12.0]
    assert reported == [("Dev", "MARKERS", 10.0, 3, "stimulus"), ("Dev", "MARKERS", 11.0, 7, "7"),
                        ("Dev", "MARKERS", 12.0, 5, "rest")]
    (entry,) = [s for s in manifest(tmp_path, fixed_clock)["devices"][0]["streams"] if s["name"] == "MARKERS"]
    assert (entry["kind"], entry["file"], entry["rows_written"]) == ("markers", f"{fixed_clock}_markers.csv", 3)
    assert (entry["first_timestamp"], entry["last_timestamp"]) == (10.0, 12.0)


def test_markers_are_written_while_recording(tmp_path, fixed_clock):
    controller = rc.RecordingController(StubController(StubDevice("Dev")), str(tmp_path))
    assert controller.start_recording()
    controller.append_marker(1.5, "marker", 1, "start")
    controller.append_marker(2.5, "note", 0, "a note, with comma")
    controller.stop_recording()
    controller.append_marker(3.5, "marker", 2, "after stop")  # ignored

    lines = (tmp_path / f"{fixed_clock}_markers.csv").read_text(encoding="utf-8").splitlines()
    assert lines == ["timestamp,type,number,name", "1.5,marker,1,start", '2.5,note,0,"a note, with comma"']


def test_two_streams_mapping_to_one_file_are_refused(tmp_path, fixed_clock):
    devices = StubController(StubDevice("A_B", streams=("C",)), StubDevice("A", streams=("B_C",)))
    controller = rc.RecordingController(devices, str(tmp_path))
    assert controller.start_recording() is False
    assert not controller.is_recording()
    assert list(tmp_path.iterdir()) == []


def test_case_only_difference_counts_as_the_same_file(tmp_path, fixed_clock):
    devices = StubController(StubDevice("dev"), StubDevice("DEV"))
    controller = rc.RecordingController(devices, str(tmp_path))
    assert controller.start_recording() is False


def test_existing_recording_is_never_overwritten(tmp_path, fixed_clock):
    existing = tmp_path / f"{fixed_clock}_Dev_DATA.csv"
    existing.write_text("keep me\n")
    controller = rc.RecordingController(StubController(StubDevice("Dev")), str(tmp_path))
    assert controller.start_recording() is False and not controller.is_recording()
    assert existing.read_text() == "keep me\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == [existing.name]


def test_existing_session_file_is_never_overwritten(tmp_path, fixed_clock):
    existing = tmp_path / f"{fixed_clock}_session.json"
    existing.write_text("{}")
    controller = rc.RecordingController(StubController(StubDevice("Dev")), str(tmp_path))
    assert controller.start_recording() is False
    assert existing.read_text() == "{}"


def test_unusable_output_folder_fails_cleanly(tmp_path):
    not_a_folder = tmp_path / "file.txt"
    not_a_folder.write_text("x")
    controller = rc.RecordingController(StubController(StubDevice("Dev")), str(not_a_folder))
    assert controller.start_recording() is False and not controller.is_recording()


def test_failure_while_creating_files_undoes_the_start(tmp_path, fixed_clock, monkeypatch):
    devices = StubController(StubDevice("Muse", streams=("EEG", "OPTICS", "ACCGYRO")))
    controller = rc.RecordingController(devices, str(tmp_path))
    real_open = open
    opened = []

    def second_file_fails(path, *args, **kwargs):
        opened.append(path)
        if len(opened) == 2:
            raise PermissionError("access denied")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(session_writers, "open", second_file_fails, raising=False)
    assert controller.start_recording() is False
    assert not controller.is_recording()
    assert controller.recording_threads == {} and controller._writer is None
    assert list(tmp_path.iterdir()) == []  # the first file was removed again

    monkeypatch.undo()
    assert controller.start_recording()  # a later start begins clean
    controller.stop_recording()
    assert len(list(tmp_path.iterdir())) == 5  # 3 streams, markers, session file


def test_failing_session_file_undoes_the_start(tmp_path, fixed_clock, monkeypatch):
    def refuse(path, manifest):
        raise PermissionError("access denied")

    monkeypatch.setattr(rc.session_manifest, "write_new", refuse)
    controller = rc.RecordingController(StubController(StubDevice("Dev")), str(tmp_path))
    assert controller.start_recording() is False and not controller.is_recording()
    assert list(tmp_path.iterdir()) == []


def test_start_without_reading_devices_fails(tmp_path):
    assert rc.RecordingController(StubController(), str(tmp_path)).start_recording() is False


def test_pause_resume_need_an_active_recording(tmp_path):
    controller = rc.RecordingController(StubController(StubDevice("Dev")), str(tmp_path))
    assert controller.pause_recording() is False
    assert controller.resume_recording() is False
    assert controller.stop_recording() is False


def test_previews_are_arrays_made_off_the_gui_thread():
    block = rc.RecordingController._preview_block([[1.0, 2.0, 3.0], [2.0, 4.0, 6.0]])
    assert isinstance(block, np.ndarray) and block.shape == (2, 3) and block.dtype == np.float64
    ragged = [[1.0, 2.0], [2.0]]
    assert rc.RecordingController._preview_block(ragged) is ragged  # left as lists


def test_calibration_files_are_saved_with_the_recording(tmp_path, fixed_clock, caplog):
    c23 = StubDevice("C23")
    c23.report = {"summary": "ok", "columns": ["Channel"], "rows": [["S1-D1"]], "files": {
        "calib.txt": b"[general]\r\r\n",  # bytes as given (CortiView's line ends)
        "notes.txt": "text é",  # text: UTF-8
        "bad/name.txt": b"x",  # not a usable file name
        "number.txt": 5,  # not bytes or text
    }}
    controller = rc.RecordingController(StubController(c23, StubDevice("Berry")), str(tmp_path))
    assert controller.start_recording()
    assert (tmp_path / f"{fixed_clock}_C23_calib.txt").read_bytes() == b"[general]\r\r\n"
    assert (tmp_path / f"{fixed_clock}_C23_notes.txt").read_text(encoding="utf-8") == "text é"
    assert not list(tmp_path.glob("*name.txt")) and not list(tmp_path.glob("*number.txt"))
    assert "'bad/name.txt' not saved" in caplog.text and "'number.txt' not saved" in caplog.text
    assert controller.stop_recording()
    c23_entry, berry_entry = manifest(tmp_path, fixed_clock)["devices"]
    assert c23_entry["calibration_files"] == [f"{fixed_clock}_C23_calib.txt", f"{fixed_clock}_C23_notes.txt"]
    assert "files" not in c23_entry["calibration"] and berry_entry["calibration_files"] == []


def test_an_existing_calibration_file_is_never_overwritten(tmp_path, fixed_clock):
    existing = tmp_path / f"{fixed_clock}_C23_calib.txt"
    existing.write_text("keep me\n")
    c23 = StubDevice("C23")
    c23.report = {"files": {"calib.txt": b"new"}}
    controller = rc.RecordingController(StubController(c23), str(tmp_path))
    assert controller.start_recording() is False
    assert existing.read_text() == "keep me\n" and sorted(p.name for p in tmp_path.iterdir()) == [existing.name]


def test_a_calibration_file_that_cannot_be_written_undoes_the_start(tmp_path, fixed_clock, monkeypatch):
    c23 = StubDevice("C23")
    c23.report = {"files": {"calib.txt": b"x"}}
    controller = rc.RecordingController(StubController(c23), str(tmp_path))
    real_open = open

    def failing_open(file, mode="r", *args, **kwargs):
        if str(file).endswith("_calib.txt"):
            raise PermissionError("denied")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr("builtins.open", failing_open)
    assert controller.start_recording() is False and not controller.is_recording()
    assert list(tmp_path.iterdir()) == []  # the CSVs made before it are removed


# ── XDF ──────────────────────────────────────────────────────────────────────

pyxdf = pytest.importorskip("pyxdf")


def load_xdf(path):
    """Streams by name as pyxdf reads them (no clock or jitter processing), and the file header."""
    streams, header = pyxdf.load_xdf(str(path), synchronize_clocks=False, dejitter_timestamps=False)
    return {stream["info"]["name"][0]: stream for stream in streams}, header


def labels(stream):
    return [channel["label"][0] for channel in stream["info"]["desc"][0]["channels"][0]["channel"]]


def test_xdf_keeps_the_whole_session_in_one_file(tmp_path, fixed_clock):
    muse = StubDevice("Muse", streams=("EEG", "OPTICS"))
    c23 = StubDevice("C23", channels=("S1-D1 760", "S1-D1 850"))
    c23.get_streams()["DATA"].set_signals_info(["S1-D1 760", "S1-D1 850"], [{"unit": "V", "wavelength": 760},
                                                                          {"unit": "V", "wavelength": 850}])
    c23.report = {"summary": "ok", "files": {"calib.txt": b"[general]\r\r\nversion = 1\r\r\n"}}
    marker_stream = c23._streams["MARKERS"] = DeviceStream("MARKERS", ["marker"], kind=DeviceStream.MARKERS)
    controller = rc.RecordingController(StubController(muse, c23), str(tmp_path), "xdf")
    assert controller.start_recording(session_info={"preset": "Lab"}, marker_names={3: "stimulus"})
    eeg, optics = muse.get_streams().values()
    push(eeg, 0, 250)
    push_block(optics, 0, 1000)  # one chunk of more than 255 samples
    push(c23.get_streams()["DATA"], 0, 30)
    marker_stream.data_queue.put({"timestamp": 12.0, "data": [3.0]})
    for stream in (eeg, optics, c23.get_streams()["DATA"], marker_stream):
        drained(stream)
    controller.append_marker(5.5, "marker", 1, "Start")
    assert controller.pause_recording() and controller.resume_recording()
    assert controller.stop_recording()

    assert [p.name for p in tmp_path.iterdir()] == [f"{fixed_clock}.xdf"]  # one file, nothing else
    streams, header = load_xdf(tmp_path / f"{fixed_clock}.xdf")
    assert header["info"]["writer"] == ["Signal Recorder"]
    assert sorted(streams) == ["C23:DATA", "Events", "Files", "Muse:EEG", "Muse:OPTICS", "Session"]

    stream = streams["Muse:EEG"]
    assert stream["info"]["channel_format"] == ["float32"] and stream["info"]["nominal_srate"] == ["10.0"]
    assert labels(stream) == ["x", "y"]
    assert stream["time_stamps"].tolist() == [float(k) for k in range(250)]
    assert stream["time_series"].dtype == np.float32
    assert stream["time_series"].tolist() == [[k, -k] for k in range(250)]
    assert stream["footer"]["info"]["sample_count"] == ["250"]
    assert len(streams["Muse:OPTICS"]["time_stamps"]) == 1000
    c23_channels = streams["C23:DATA"]["info"]["desc"][0]["channels"][0]["channel"]
    assert [(c["label"][0], c["unit"][0], c["wavelength"][0]) for c in c23_channels] == [
        ("S1-D1 760", "V", "760"), ("S1-D1 850", "V", "850")]

    events = streams["Events"]
    assert labels(events) == ["type", "number", "name"]
    assert events["time_series"] == [["device_marker", "3", "stimulus"], ["marker", "1", "Start"],
                                     ["pause", "0", ""], ["resume", "0", ""]]
    assert events["time_stamps"][:2].tolist() == [12.0, 5.5]

    started, stopped = (json.loads(row[0]) for row in streams["Session"]["time_series"])
    assert started["stopped_at"] is None and stopped["stopped_at"] is not None
    assert started["output_format"] == "xdf" and started["session"] == {"preset": "Lab"}
    muse_entry, c23_entry = stopped["devices"]
    assert [(s["name"], s["file"], s["rows_written"]) for s in muse_entry["streams"]] == [
        ("EEG", f"{fixed_clock}.xdf", 250), ("OPTICS", f"{fixed_clock}.xdf", 1000)]
    assert c23_entry["calibration_files"] == [f"{fixed_clock}_C23_calib.txt"]
    (name, content), = streams["Files"]["time_series"]
    assert name == f"{fixed_clock}_C23_calib.txt"
    assert base64.b64decode(content) == b"[general]\r\r\nversion = 1\r\r\n"  # bytes as given


def test_an_xdf_file_is_readable_without_stop(tmp_path, fixed_clock):
    """After a crash (no Stop: no footers, no final session info) all written rows are there."""
    device = StubDevice("Dev")
    controller = rc.RecordingController(StubController(device), str(tmp_path), "xdf")
    assert controller.start_recording()
    push(device.get_streams()["DATA"], 0, 300)
    drained(device.get_streams()["DATA"])
    path = tmp_path / f"{fixed_clock}.xdf"
    assert wait_until(lambda: len(load_xdf(path)[0]["Dev:DATA"]["time_stamps"]) == 300, timeout=3)
    streams, _ = load_xdf(path)
    assert len(streams["Session"]["time_series"]) == 1 and "footer" not in streams["Dev:DATA"]
    controller.stop_recording()


def test_xdf_rows_with_fewer_or_more_values_than_channels():
    entry = session_writers._XdfStream(1, channels=2)
    times, values = session_writers.XdfSessionWriter._arrays(entry, ("D", "S"), [[1.0, 5.0], [2.0, 6.0, 7.0, 8.0]])
    assert times.tolist() == [1.0, 2.0] and np.isnan(values[0, 1]) and values[1].tolist() == [6.0, 7.0]
    assert entry.warned  # the extra value is left out, with one warning


def test_an_existing_xdf_file_is_never_overwritten(tmp_path, fixed_clock):
    existing = tmp_path / f"{fixed_clock}.xdf"
    existing.write_bytes(b"keep")
    controller = rc.RecordingController(StubController(StubDevice("Dev")), str(tmp_path), "xdf")
    assert controller.start_recording() is False and existing.read_bytes() == b"keep"


def test_an_unknown_output_format_is_refused(tmp_path):
    with pytest.raises(ValueError, match="Unknown output format 'mp3'"):
        rc.RecordingController(StubController(), str(tmp_path), "mp3")
