"""PresetStore: local presets file seeded from the shipped one, never wiped, written atomically."""

import json

import pytest

import src.gui.services.preset_store as store_module
from src.gui.models.presets import DevicePreset, MarkerConfig, RecordingPreset
from src.gui.services.preset_store import PresetStore, PresetStoreError

SHIPPED = {
    "version": 1,
    "last_used": "B",
    "presets": [
        RecordingPreset(name="A").to_dict(),
        RecordingPreset(name="B", output_dir="D:/data").to_dict(),
    ],
}

UNREADABLE = {
    "truncated JSON": '{"presets": [{"name": "Mine"',
    "merge conflict": '<<<<<<< HEAD\n{"presets": []}\n=======\n{"presets": [1]}\n>>>>>>> branch\n',
    "empty file": "",
    "a list": "[]",
    "presets not a list": '{"presets": {"name": "Mine"}}',
}


@pytest.fixture
def local(tmp_path):
    return tmp_path / "presets.local.json"


def new_store(path, seed=None):
    return PresetStore(path, seed_path=seed)


def names(store):
    return [p.name for p in store.list_presets()]


def test_first_run_copies_the_shipped_presets(tmp_path, local):
    shipped = tmp_path / "recording_presets.json"
    shipped.write_text(json.dumps(SHIPPED), encoding="utf-8")
    store = new_store(local, shipped)
    assert json.loads(local.read_text(encoding="utf-8")) == SHIPPED
    assert names(store) == ["A", "B"] and store.get_last_used_name() == "B"

    store.save_preset(RecordingPreset(name="C"))
    store.set_last_used_name("A")
    assert json.loads(shipped.read_text(encoding="utf-8")) == SHIPPED  # never written


@pytest.mark.parametrize("shipped_content", [None, "not json"])
def test_first_run_without_usable_shipped_presets_uses_the_simulator(tmp_path, local, shipped_content):
    shipped = tmp_path / "recording_presets.json"
    if shipped_content is not None:
        shipped.write_text(shipped_content, encoding="utf-8")
    store = new_store(local, shipped)
    assert names(store) == ["Simulator"] and store.get_last_used_name() == "Simulator"
    assert store.get_preset("simulator").devices[0].class_name == "SpectrumC23Sim"  # ignoring case
    assert store.problems() == []


def test_save_replace_and_delete(local):
    store = new_store(local)
    channels = [{"input": 0, "name": "CO2", "min_v": 0.0, "max_v": 5.0,
                 "min_value": 0.0, "max_value": 500.0, "fs": 30.0}]
    preset = RecordingPreset(
        name="Mine",
        output_dir="D:/data",
        devices=[DevicePreset("dt9800", "DT9800", "ADC", {"channel_type": "differential", "channels": channels},
                              enabled=False, enabled_streams=[])],
        markers=[MarkerConfig(1, "go"), MarkerConfig(7, "stop")],
    )
    store.save_preset(preset)
    assert store.get_preset("MINE") == preset
    assert store.get_last_used_name() == "Mine"

    preset.output_dir = "E:/data"
    store.save_preset(preset)
    assert names(store) == ["Simulator", "Mine"]
    assert store.get_preset("Mine").output_dir == "E:/data"

    assert store.delete_preset("mine")
    assert store.get_last_used_name() == "Simulator"
    assert not store.delete_preset("mine")


def test_file_format(local):
    store = new_store(local)
    store.save_preset(RecordingPreset(name="Mine"))
    payload = json.loads(local.read_text(encoding="utf-8"))
    assert local.read_text(encoding="utf-8") == json.dumps(payload, indent=2)


def test_from_dict_fills_defaults():
    preset = RecordingPreset.from_dict({"name": " x ", "devices": [
        {"directory_name": "spectrum_c23", "class_name": "SpectrumC23Sim", "enabled_streams": [" DATA ", ""]},
        "not a device",
    ]})
    assert preset.name == "x" and preset.output_dir == "./recordings"
    assert preset.experiment_path == ""  # no experiment by default
    assert preset.output_format == "csv"  # CSV files by default (and for older presets)
    assert [m.number for m in preset.markers] == [1, 2, 3, 4, 5]
    (device,) = preset.devices
    assert device.device_name == "UnnamedDevice" and device.enabled_streams == ["DATA"]


def test_an_old_session_wide_health_interval_moves_into_each_device():
    preset = RecordingPreset.from_dict({"name": "Old", "health_check_interval_s": 5, "devices": [
        {"directory_name": "spectrum_c23", "class_name": "SpectrumC23Sim", "init_kwargs": {"sampling_rate": 35.0}},
        {"directory_name": "dt9800", "class_name": "DT9800", "init_kwargs": {"health_check_interval_s": 1.0}},
    ]})
    assert [d.init_kwargs.get("health_check_interval_s") for d in preset.devices] == [5.0, 1.0]  # own value kept
    assert "health_check_interval_s" not in preset.to_dict()  # no longer a session setting


@pytest.mark.parametrize("content", list(UNREADABLE.values()), ids=list(UNREADABLE))
def test_unreadable_presets_file_is_not_overwritten(tmp_path, local, content):
    shipped = tmp_path / "recording_presets.json"
    shipped.write_text(json.dumps(SHIPPED), encoding="utf-8")
    local.write_text(content, encoding="utf-8")
    store = new_store(local, shipped)

    assert names(store) == ["A", "B"]  # the shipped presets are shown instead
    assert store.load_error and str(local) in store.load_error and "can't be read" in store.load_error
    assert store.problems() == [store.load_error]
    with pytest.raises(PresetStoreError, match="can't be read"):
        store.save_preset(RecordingPreset(name="Mine"))
    with pytest.raises(PresetStoreError):
        store.delete_preset("A")
    store.set_last_used_name("A")  # quietly ignored
    assert local.read_text(encoding="utf-8") == content


def test_a_fixed_file_is_used_again(local):
    local.write_text(UNREADABLE["truncated JSON"], encoding="utf-8")
    store = new_store(local)
    assert store.load_error
    local.write_text(json.dumps(SHIPPED), encoding="utf-8")
    assert names(store) == ["A", "B"] and store.load_error is None
    store.save_preset(RecordingPreset(name="C"))
    assert names(store) == ["A", "B", "C"]


def test_unreadable_entries_are_hidden_but_kept(local):
    broken_markers = dict(RecordingPreset(name="Broken").to_dict(), markers=[{"name": "no number"}])
    broken_number = dict(RecordingPreset(name="Odd").to_dict(), plot_window_s="fast")
    entries = [RecordingPreset(name="Good").to_dict(), broken_markers, "junk", broken_number]
    local.write_text(json.dumps({"version": 1, "last_used": "Good", "presets": entries}), encoding="utf-8")
    store = new_store(local)

    assert names(store) == ["Good"]
    problems = store.problems()
    assert len(problems) == 3
    assert problems[0].startswith("Preset 2 ('Broken')") and "kept in the file" in problems[0]

    store.save_preset(RecordingPreset(name="New"))
    store.delete_preset("Good")
    saved = json.loads(local.read_text(encoding="utf-8"))["presets"]
    assert saved[:3] == [broken_markers, "junk", broken_number]  # untouched
    assert saved[3]["name"] == "New"


def test_saving_a_good_preset_replaces_a_broken_one_of_the_same_name(local):
    broken = dict(RecordingPreset(name="Mine").to_dict(), markers=[{}])
    local.write_text(json.dumps({"presets": [broken]}), encoding="utf-8")
    store = new_store(local)
    assert names(store) == []
    store.save_preset(RecordingPreset(name="mine"))
    assert names(store) == ["mine"]


def test_interrupted_write_leaves_the_old_file(local, monkeypatch):
    store = new_store(local)
    before = local.read_text(encoding="utf-8")

    def crash_mid_write(payload, handle, **kwargs):
        handle.write('{"presets": [')
        raise OSError("disk full")

    monkeypatch.setattr(store_module.json, "dump", crash_mid_write)
    with pytest.raises(PresetStoreError, match="Could not save the presets to .*disk full"):
        store.save_preset(RecordingPreset(name="Mine"))
    assert local.read_text(encoding="utf-8") == before
    assert [p.name for p in local.parent.iterdir()] == [local.name]  # no temporary file left


def test_briefly_locked_file_is_retried(local, monkeypatch):
    store = new_store(local)
    real_replace = store_module.os.replace
    calls = []

    def locked_twice(src, dst):
        calls.append(dst)
        if len(calls) <= 2:
            raise PermissionError("in use")
        real_replace(src, dst)

    monkeypatch.setattr(store_module.os, "replace", locked_twice)
    monkeypatch.setattr(store_module.time, "sleep", lambda s: None)
    store.save_preset(RecordingPreset(name="Mine"))
    assert len(calls) == 3 and names(store) == ["Simulator", "Mine"]


def test_a_file_that_stays_locked_is_reported(local, monkeypatch):
    store = new_store(local)
    before = local.read_text(encoding="utf-8")

    def always_locked(src, dst):
        raise PermissionError("in use")

    monkeypatch.setattr(store_module.os, "replace", always_locked)
    monkeypatch.setattr(store_module.time, "sleep", lambda s: None)
    with pytest.raises(PresetStoreError, match="in use"):
        store.save_preset(RecordingPreset(name="Mine"))
    store.set_last_used_name("Other")  # never raises
    assert local.read_text(encoding="utf-8") == before
    assert [p.name for p in local.parent.iterdir()] == [local.name]


def test_remembering_the_same_preset_does_not_rewrite_the_file(local, monkeypatch):
    store = new_store(local)
    writes = []
    real_write = store._write_payload
    monkeypatch.setattr(store, "_write_payload", lambda payload: (writes.append(1), real_write(payload)))
    store.set_last_used_name("Simulator")  # already the last used
    assert writes == []
    store.set_last_used_name("Other")
    assert writes == [1] and store.get_last_used_name() == "Other"


def test_the_experiment_is_saved_with_the_preset(local):
    store = new_store(local)
    store.save_preset(RecordingPreset(name="Exp", experiment_path="D:/experiments/bh/start.bat"))
    assert store.get_preset("Exp").experiment_path == "D:/experiments/bh/start.bat"
    assert json.loads(local.read_text(encoding="utf-8"))["presets"][-1]["experiment_path"] == (
        "D:/experiments/bh/start.bat")


@pytest.mark.parametrize("stored, loaded", [("xdf", "xdf"), ("hdf5", "hdf5"), ("csv", "csv"), ("mp3", "csv"),
                                           (None, "csv")])
def test_the_output_format_is_saved_with_the_preset(local, stored, loaded):
    store = new_store(local)
    store.save_preset(RecordingPreset(name="Fmt", output_format="xdf"))
    assert store.get_preset("Fmt").output_format == "xdf"
    assert RecordingPreset.from_dict({"name": "x", "output_format": stored}).output_format == loaded


def test_the_snirf_choice_is_saved_with_the_preset(local):
    store = new_store(local)
    store.save_preset(RecordingPreset(name="Nirs", output_format="hdf5", hdf5_snirf=True))
    assert store.get_preset("Nirs").hdf5_snirf is True
    assert RecordingPreset.from_dict({"name": "x"}).hdf5_snirf is False  # off by default (and for older presets)
    assert RecordingPreset.from_dict({"name": "x", "hdf5_snirf": "yes"}).hdf5_snirf is False
