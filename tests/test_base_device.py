import threading

import numpy as np
import pytest

from src.plugins.devices.base_device import DeviceStream, SampleBlock
from src.plugins.devices.config_schema import ConfigField
from tests.fakes.fake_device import FakeDevice


def test_add_stream_rejects_invalid_and_duplicate_names():
    device = FakeDevice(device_name="Dev")
    with pytest.raises(ValueError, match=r"\[Dev\] Stream name 'a/b' must not contain '/'"):
        device._add_stream("a/b")
    with pytest.raises(ValueError, match="already used"):
        device._add_stream("data")  # "DATA" exists, ignoring case
    assert list(device.streams) == ["DATA"]
    device._add_stream("EXTRA")
    assert list(device.streams) == ["DATA", "EXTRA"]


def test_device_stream_counter_is_thread_safe():
    stream = DeviceStream("S", ["x"])

    def bump():
        for _ in range(10_000):
            stream.increment_sample_count()

    threads = [threading.Thread(target=bump) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert stream.get_sample_count() == 40_000
    stream.reset_sample_count()
    assert stream.get_sample_count() == 0


def test_reset_queue_replaces_the_queue():
    stream = DeviceStream("S")
    old = stream.get_data_queue()
    old.put({"timestamp": 0.0, "data": []})
    stream.reset_queue()
    assert stream.get_data_queue() is not old and stream.get_data_queue().empty()


def test_default_validate_config_checks_declared_types():
    class Dev(FakeDevice):
        @classmethod
        def config_schema(cls):
            return (ConfigField("rate_hz", 1.0), ConfigField("flag", True))

    assert Dev.validate_config({"rate_hz": 2, "flag": False, "undeclared": object()}) == []
    assert Dev.validate_config({"flag": "yes"}) == ["'flag' must be on or off (true/false), not 'yes'"]


def test_is_calibrated_without_calibration_requirement():
    assert FakeDevice().is_calibrated()
    device = FakeDevice(needs_calibration=True)
    assert not device.is_calibrated()


def test_sample_block_shapes():
    block = SampleBlock.of([1, 2], [3, 4])  # one channel given as (n,)
    assert block.values.shape == (2, 1) and len(block) == 2
    assert block.rows() == [[1.0, 3.0], [2.0, 4.0]]
    assert SampleBlock.of([1], [[5, 6]]).rows() == [[1.0, 5.0, 6.0]]
    empty = SampleBlock.of([], [])
    assert len(empty) == 0 and empty.rows() == []
    with pytest.raises(ValueError, match="2 timestamps but values of shape"):
        SampleBlock.of([1, 2], [[1, 2, 3]])
    with pytest.raises(ValueError):
        SampleBlock.of([1], ["not a number"])


def test_from_items_joins_samples_and_blocks_in_order():
    items = [
        {"timestamp": 0.0, "data": [0.0, 10.0]},
        SampleBlock.of([1.0, 2.0], [[1.0, 11.0], [2.0, 12.0]]),
        {"timestamp": 3.0, "data": [3.0, 13.0]},
        {"timestamp": 4.0, "data": [4.0, 14.0]},
    ]
    assert SampleBlock.from_items(items).rows() == [[float(k), float(k), 10.0 + k] for k in range(5)]
    assert len(SampleBlock.from_items([])) == 0
    with pytest.raises(ValueError):  # samples with different numbers of values
        SampleBlock.from_items([{"timestamp": 0.0, "data": [1.0]}, {"timestamp": 1.0, "data": [1.0, 2.0]}])


def test_put_samples_queues_one_block_and_counts_its_samples():
    stream = DeviceStream("S", ["x"])
    stream.put_samples(np.arange(5.0), np.arange(5.0) * 2)
    stream.put_samples([], [])  # nothing to queue
    assert stream.get_sample_count() == 5
    (block,) = [stream.get_data_queue().get_nowait() for _ in range(stream.get_data_queue().qsize())]
    assert isinstance(block, SampleBlock)
    assert block.rows() == [[float(k), 2.0 * k] for k in range(5)]
    stream.increment_sample_count(3)
    assert stream.get_sample_count() == 8


def test_messages_for_the_user_are_taken_once():
    device = FakeDevice()
    device._notify_user("first")
    device._notify_user("second")
    assert device.take_user_notices() == ["first", "second"]
    assert device.take_user_notices() == []


def test_marker_streams():
    device = FakeDevice()
    markers = device._add_stream("MARKERS", ["marker"], kind=DeviceStream.MARKERS)
    assert markers.is_marker_stream and not device.get_stream("DATA").is_marker_stream
    assert device.get_stream("DATA").kind == DeviceStream.SIGNALS
    with pytest.raises(ValueError, match="Stream kind must be"):
        DeviceStream("X", kind="events")


def test_battery_report():
    device = FakeDevice()
    assert device.get_battery() is None
    device._set_battery(42, charging=True, minutes_to_full=30)
    report = device.get_battery()
    assert report == {"percent": 42.0, "charging": True, "minutes_to_full": 30}
    report["percent"] = 0  # a copy
    assert device.get_battery()["percent"] == 42.0
