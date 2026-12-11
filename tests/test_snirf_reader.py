"""Reading SNIRF files of other programs (CortiView, Homer3, MNE…): devices, streams and channels
from /nirs, its data blocks and aux signals, markers from stim groups, the start from the tags;
time windows read from the file; odd files explained."""
from datetime import datetime
from pathlib import Path

import h5py
import numpy as np
import pytest

from src.recording_io import MARKER, RecordingError, open_session
from src.recording_io.snirf import SnirfReader

EXAMPLE = next(iter(sorted(Path("local").glob("SRS_*.snirf"))), None)
STR = h5py.string_dtype("utf-8")


def text(group, name, value):
    group.create_dataset(name, data=value, dtype=STR)


def number(group, name, value):
    group.create_dataset(name, data=np.int32(value))


def write_snirf(path, *, groups=1, hb=False, regular_time=False, compact=False, aux_rates=(10.0, 10.0),
                tags=None, lists_short=False):
    """A SNIRF file as CortiView writes it: data1 = 2 pairs × 2 wavelengths at 10 Hz for 10 s,
    aux signals, stims; optionally an Hb block, a [start, spacing] time, compact measurementLists."""
    count = 100
    times = np.arange(count) / 10.0
    with h5py.File(path, "w") as h5:
        text(h5, "formatVersion", "1.1")
        for index in range(1, groups + 1):
            nirs = h5.create_group("nirs" if groups == 1 else f"nirs{index}")
            meta = nirs.create_group("metaDataTags")
            for key, value in {"SubjectID": "P01", "MeasurementDate": "2026-11-03", "MeasurementTime": "13:03:19",
                               "LengthUnit": "mm", "TimeUnit": "s", "FrequencyUnit": "Hz", "AppName": "Cortiview",
                               "SoftwareVersion": "1.2.0", "Model": "c23", "SerialNumber": f"C23{index}",
                               **(tags or {})}.items():
                text(meta, key, value)
            meta.create_dataset("device_timestamp", data=times)  # an array tag: not device info
            probe = nirs.create_group("probe")
            probe.create_dataset("wavelengths", data=[760.0, 850.0])
            probe.create_dataset("sourceLabels", data=["S13", "S14"], dtype=STR)
            probe.create_dataset("detectorLabels", data=["D9"], dtype=STR)
            data = nirs.create_group("data1")
            data.create_dataset("time", data=[0.0, 0.1] if regular_time else times)
            columns = [(s, 1, w) for w in (1, 2) for s in (1, 2)]
            data.create_dataset("dataTimeSeries", data=np.column_stack(
                [times * 0 + 10 * s + w + times for s, _, w in columns]))
            if compact:
                lists = data.create_group("measurementLists")
                lists.create_dataset("sourceIndex", data=np.int32([c[0] for c in columns]))
                lists.create_dataset("detectorIndex", data=np.int32([c[1] for c in columns]))
                lists.create_dataset("wavelengthIndex", data=np.int32([c[2] for c in columns]))
                lists.create_dataset("dataType", data=np.int32([1] * len(columns)))
                lists.create_dataset("dataTypeIndex", data=np.int32([1] * len(columns)))
            else:
                for position, (s, d, w) in enumerate(columns[:3] if lists_short else columns, start=1):
                    entry = data.create_group(f"measurementList{position}")
                    for key, value in (("sourceIndex", s), ("detectorIndex", d), ("wavelengthIndex", w),
                                       ("dataType", 1), ("dataTypeIndex", 1)):
                        number(entry, key, value)
            if hb:
                block = nirs.create_group("data2")
                block.create_dataset("time", data=times)
                block.create_dataset("dataTimeSeries", data=np.column_stack([times, -times]))
                for position, label in enumerate(("HbO", "HbR"), start=1):
                    entry = block.create_group(f"measurementList{position}")
                    for key, value in (("sourceIndex", 1), ("detectorIndex", 1), ("wavelengthIndex", 1),
                                       ("dataType", 99999), ("dataTypeIndex", 1)):
                        number(entry, key, value)
                    text(entry, "dataTypeLabel", label)
                    text(entry, "dataUnit", "uM")
            for position, (name, rate) in enumerate(zip(("acc-x", "acc-y"), aux_rates), start=1):
                aux = nirs.create_group(f"aux{position}")
                text(aux, "name", name)
                aux_times = np.arange(int(10 * rate)) / rate
                aux.create_dataset("time", data=aux_times)
                aux.create_dataset("dataTimeSeries", data=(aux_times * position).reshape(-1, 1))
            for position, (name, onsets) in enumerate((("11", [1.0]), ("18", [3.0, 7.5])), start=1):
                stim = nirs.create_group(f"stim{position}")
                text(stim, "name", name)
                stim.create_dataset("data", data=[[onset, 1.0, float(name)] for onset in onsets])
    return path


def test_a_cortiview_snirf_file(tmp_path):
    reader = open_session(write_snirf(tmp_path / "study.snirf"))
    assert isinstance(reader, SnirfReader)
    session = reader.session
    assert session.format == "SNIRF 1.1 (Cortiview 1.2.0)" and session.problems == ()
    assert session.id == "study" and session.title == "P01" and session.files == (tmp_path / "study.snirf",)
    assert session.started_at == datetime(2026, 11, 3, 13, 3, 19).astimezone()
    assert session.unix_offset == session.started_at.timestamp()
    (device,) = session.devices
    assert device.name == "c23 C231" and device.info["SerialNumber"] == "C231"
    assert "device_timestamp" not in device.info  # array tags are left out
    intensity, aux = device.streams
    assert intensity.id == "c23 C231:Intensity"
    assert [c.name for c in intensity.channels] == ["S13-D9 760", "S14-D9 760", "S13-D9 850", "S14-D9 850"]
    assert intensity.channels[3].details == {"source": 2, "detector": 1, "data_type": 1, "wavelength": 850.0}
    assert (intensity.sampling_rate_hz, intensity.sample_count, intensity.first_time, intensity.last_time) == (
        pytest.approx(10.0), 100, 0.0, pytest.approx(9.9))
    assert aux.name == "AUX" and [c.name for c in aux.channels] == ["acc-x", "acc-y"]  # one shared time
    assert [(e.time, e.category, e.label, e.number) for e in session.events] == [
        (1.0, MARKER, "11", 11.0), (3.0, MARKER, "18", 18.0), (7.5, MARKER, "18", 18.0)]
    assert session.events[0].describe() == "Stim 11 (1 s)"
    assert (session.start_time, session.end_time) == (0.0, pytest.approx(9.9))

    data = reader.read(intensity.id, 2.0, 2.2)
    assert data.times.tolist() == pytest.approx([2.0, 2.1, 2.2]) and data.values.dtype == np.float32
    assert data.values[0].tolist() == pytest.approx([13.0, 23.0, 14.0, 24.0])
    both = reader.read(aux.id)
    assert both.values.shape == (100, 2) and both.values[10].tolist() == pytest.approx([1.0, 2.0])
    seen = []
    reader.read(intensity.id, progress=seen.append)
    assert seen[-1] == 1.0
    with pytest.raises(RecordingError, match="not a signal stream"):
        reader.read("c23 C231:nothing")
    reader.close()


def test_hb_blocks_regular_time_compact_lists_and_aux_at_other_rates(tmp_path):
    path = write_snirf(tmp_path / "hb.snirf", hb=True, regular_time=True, compact=True, aux_rates=(10.0, 50.0),
                       tags={"Model": "", "SerialNumber": "", "SubjectID": "default"})
    reader = open_session(path)
    session = reader.session
    assert session.title == "" and session.problems == ()  # "default" is no subject
    (device,) = session.devices
    assert device.name == "NIRS"
    assert [s.name for s in device.streams] == ["Intensity", "Hb", "acc-x", "acc-y"]  # aux at two rates
    intensity, hb, _, fast = device.streams
    assert [c.name for c in intensity.channels][:2] == ["S13-D9 760", "S14-D9 760"]  # from the compact lists
    assert [(c.name, c.unit) for c in hb.channels] == [("S13-D9 HbO", "uM"), ("S13-D9 HbR", "uM")]
    assert intensity.sample_count == 100 and intensity.last_time == pytest.approx(9.9)  # from [start, spacing]
    assert reader.read(intensity.id).times[:3].tolist() == pytest.approx([0.0, 0.1, 0.2])
    assert fast.sampling_rate_hz == pytest.approx(50.0) and len(reader.read(fast.id)) == 500
    reader.close()


def test_odd_files_are_explained(tmp_path):
    reader = open_session(write_snirf(tmp_path / "short.snirf", lists_short=True))
    assert any("4 columns but 3 measurement lists" in p for p in reader.session.problems)
    assert [c.name for c in reader.session.streams()[0].channels] == ["ch1", "ch2", "ch3", "ch4"]
    reader.close()
    empty = tmp_path / "empty.snirf"
    with h5py.File(empty, "w") as h5:
        h5["x"] = [1]
    assert not SnirfReader.probe(empty)
    with pytest.raises(RecordingError, match="not part of a recording"):
        open_session(empty)
    not_hdf5 = tmp_path / "text.snirf"
    not_hdf5.write_text("hello")
    assert not SnirfReader.probe(not_hdf5)


def test_several_nirs_groups_are_several_devices(tmp_path):
    reader = open_session(write_snirf(tmp_path / "two.snirf", groups=2))
    session = reader.session
    assert [d.name for d in session.devices] == ["c23 C231", "c23 C232"]
    assert len(session.events) == 6 and session.events[0].describe().startswith("c23 C231: Stim 11")
    reader.close()


def test_the_recorders_own_file_renamed_to_snirf_stays_the_recorders(tmp_path, monkeypatch):
    """Its HDF5 reader comes first: the session details, not only the SNIRF part."""
    from src.recording_io.signal_recorder_hdf5 import SignalRecorderHdf5Reader
    from tests.test_recording_io_xdf import record
    import src.backend.recording_controller as rc

    class FixedDatetime(rc.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 16, 12, 0, 0)

    monkeypatch.setattr(rc, "datetime", FixedDatetime)
    assert record(tmp_path, "hdf5").complete_output()
    renamed = tmp_path / "copy.snirf"
    (tmp_path / "recording_20261016_120000.h5").rename(renamed)
    reader = open_session(renamed)
    assert isinstance(reader, SignalRecorderHdf5Reader) and reader.session.title == "Lab"
    reader.close()


@pytest.mark.skipif(EXAMPLE is None, reason="the example SNIRF file (local/SRS_*.snirf) is not here")
def test_the_example_cortiview_recording():
    reader = open_session(EXAMPLE)
    session = reader.session
    assert session.format.startswith("SNIRF 1.1 (Cortiview") and session.problems == ()
    intensity, aux = session.streams()
    assert len(intensity.channels) == 24 and intensity.channels[0].name == "S13-D9 760"
    assert len(aux.channels) == 6 and intensity.sampling_rate_hz == pytest.approx(63.0, abs=0.1)
    assert len(session.events) == 14
    assert reader.read(intensity.id, 10.0, 11.0).values.shape[1] == 24
    reader.close()
