"""Session manifest pieces: plain values, app version, device entries, atomic rewrite."""

import json
import logging
import multiprocessing
import queue
import subprocess
from dataclasses import dataclass

import numpy as np

from src.backend import session_manifest as sm
from src.backend.device_proxy import DeviceProxy
from tests.fakes.fake_device import FakeDevice
from tests.helpers import REPO_ROOT, fake_spec


@dataclass
class Detail:
    unit: str
    wavelength: int


def test_plain_makes_json_values():
    value = {"a": Detail("V", 760), "b": (np.float32(1.5), np.int64(2)), 3: object}
    assert sm.plain(value) == {"a": {"unit": "V", "wavelength": 760}, "b": [1.5, 2], "3": str(object)}
    json.dumps(sm.plain(value))


def test_app_info_reports_the_git_version():
    info = sm.app_info()
    assert info["name"] == "Signal Recorder" and info["python"] and info["platform"]
    expected = subprocess.run(
        ["git", "describe", "--always", "--dirty", "--abbrev=12"],
        cwd=REPO_ROOT, capture_output=True, text=True,
    ).stdout.strip()
    assert info["version"] == expected



def test_a_package_without_git_reports_the_commit_it_was_made_from(tmp_path, monkeypatch):
    def no_git(*args, **kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(sm.subprocess, "run", no_git)
    assert sm._git_version(tmp_path) is None
    (tmp_path / sm.PACKAGE_VERSION_FILE).write_text("5dd96f0abcde-dirty\n", encoding="utf-8")
    assert sm._git_version(tmp_path) == "5dd96f0abcde-dirty (package)"


def test_entry_of_an_in_process_device():
    device = FakeDevice("Dev", channels=3)
    stream = device.get_stream("DATA")
    stream.set_signals_info(["ch0", "ch1", "ch2"], ["ch0", Detail("V", 850), "a gain of 2"])
    device._calibration_report = {"summary": "ok", "columns": ["Channel"], "rows": [["ch0"]],
                                  "picture_svg": "<svg/>", "files": {"calib.txt": b"..."}}

    entry = sm.device_entry(device, {"DATA": "rec_Dev_DATA.csv"}, ["rec_Dev_calib.txt"])

    assert entry["plugin"] == {"module": "tests.fakes.fake_device", "class": "FakeDevice"}
    assert entry["settings"] is None
    assert entry["info"] == {"manufacturer": "Test", "model": "Fake", "serial_number": "FAKE-Dev"}
    assert entry["calibration"] == {"summary": "ok", "columns": ["Channel"], "rows": [["ch0"]]}  # no picture, files
    assert entry["calibration_files"] == ["rec_Dev_calib.txt"]
    (stream_entry,) = entry["streams"]
    assert stream_entry["file"] == "rec_Dev_DATA.csv" and stream_entry["sampling_rate_hz"] == 100.0
    assert stream_entry["channels"] == [  # details equal to the name are left out
        {"name": "ch0"},
        {"name": "ch1", "details": {"unit": "V", "wavelength": 850}},
        {"name": "ch2", "details": "a gain of 2"},
    ]


def test_entry_of_a_worker_device_uses_its_spec():
    proxy = DeviceProxy(fake_spec("P", rate_hz=50), multiprocessing.get_context("spawn"),
                        queue.Queue(), logging.INFO)
    proxy._add_stream("DATA", ["ch0"])
    proxy._device_info = {"serial_number": "FAKE-P"}  # as reported by its worker

    entry = sm.device_entry(proxy, {"DATA": "rec_P_DATA.csv"})

    assert entry["plugin"] == {"directory": "tests.fakes.fake_device", "class": "FakeDevice"}
    assert entry["settings"] == {"rate_hz": 50}
    assert entry["info"] == {"serial_number": "FAKE-P"}


def test_a_failing_get_device_info_is_logged(caplog):
    class Broken(FakeDevice):
        def get_device_info(self):
            raise RuntimeError("no info")

    entry = sm.device_entry(Broken("B"), {"DATA": "f.csv"})
    assert entry["info"] == {}
    assert "[B] get_device_info failed" in caplog.text


def test_rewrite_replaces_the_file_or_keeps_the_old_one(tmp_path, monkeypatch, caplog):
    path = tmp_path / "s.json"
    sm.write_new(path, {"v": 1})
    assert sm.rewrite(path, {"v": 2})
    assert json.loads(path.read_text()) == {"v": 2}

    def refuse(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(sm.os, "replace", refuse)
    assert sm.rewrite(path, {"v": 3}) is False
    assert json.loads(path.read_text()) == {"v": 2}
    assert [p.name for p in tmp_path.iterdir()] == ["s.json"]  # no temporary file left
    assert "Could not complete the session file" in caplog.text
