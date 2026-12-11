"""DeviceHost sample pump, in this process (no worker): blocks and the fallback."""

import asyncio
import dataclasses
import queue

import pytest

from src.backend.device_host import DeviceHost
from src.plugins.devices.base_device import SampleBlock
from tests.fakes.fake_device import FakeDevice
from tests.helpers import fake_spec, wait_until


def host_for(device):
    host = DeviceHost(fake_spec(device.device_name), None, queue.Queue())
    host.device = device
    return host


def sent(host):
    return [host.data_queue.get_nowait() for _ in range(host.data_queue.qsize())]


def test_pending_samples_go_to_the_parent_as_one_block_per_stream():
    host = host_for(FakeDevice("H", streams=["A", "B"]))
    items = [{"timestamp": 0.0, "data": [0.0, 1.0]}, SampleBlock.of([1.0, 2.0], [[1.0, 2.0], [2.0, 3.0]])]
    host._flush({"A": items, "B": []})
    ((name, block),) = sent(host)
    assert name == "A" and isinstance(block, SampleBlock)
    assert block.rows() == [[float(k), float(k), k + 1.0] for k in range(3)]


def test_samples_that_do_not_form_a_table_are_sent_as_queued(caplog):
    host = host_for(FakeDevice("H"))
    ragged = [{"timestamp": 0.0, "data": [1.0]}, {"timestamp": 1.0, "data": [1.0, 2.0]}]
    host._flush({"DATA": list(ragged)})
    host._flush({"DATA": list(ragged)})
    assert sent(host) == [("DATA", ragged), ("DATA", ragged)]
    assert caplog.text.count("can't be joined into blocks") == 1  # warned once per stream


@pytest.mark.parametrize(
    "rate_hz, block_size", [(2000, None), (20000, 100)], ids=["single-samples", "blocks"]
)
def test_the_pump_moves_every_sample_in_few_messages(rate_hz, block_size):
    device = FakeDevice("H", rate_hz=rate_hz, block_size=block_size)
    host = host_for(device)
    stream = device.get_stream("DATA")

    async def produce():
        assert await device.connect() and await device.start_data_reading()
        await asyncio.sleep(0.5)
        await device.stop_data_reading()

    host._start_pump()
    asyncio.run(produce())
    assert wait_until(stream.get_data_queue().empty, timeout=5)
    host._stop_pump()

    messages = sent(host)
    assert all(name == "DATA" and isinstance(block, SampleBlock) for name, block in messages)
    rows = SampleBlock.from_items([block for _, block in messages]).rows()
    assert len(rows) == stream.get_sample_count() > 0
    assert [row[1] for row in rows] == [float(k) for k in range(len(rows))]  # nothing lost or doubled
    assert len(messages) < len(rows) / (block_size or 1) / 2  # many queue items per message


def test_stream_details_and_device_info_cross_as_plain_values(caplog):
    @dataclasses.dataclass
    class Detail:
        unit: str

    class Broken(FakeDevice):
        def get_device_info(self):
            raise RuntimeError("no info")

    host = host_for(Broken("H", channels=1))
    host.device.get_stream("DATA").set_signals_info(["ch0"], [Detail("uV")])
    (meta,) = host._stream_metadata()
    assert meta["details"] == [{"unit": "uV"}]  # a dict, so the session file keeps the fields
    assert host._device_info() == {}  # a failing plugin doesn't break connect or start
    assert "[H] get_device_info failed" in caplog.text


def test_battery_changes_go_to_the_parent_once():
    device = FakeDevice("H")
    host = host_for(device)
    host._send_status()
    assert sent(host) == []  # nothing to report
    device._set_battery(80)
    host._send_status()
    host._send_status()
    assert sent(host) == [(None, {"battery": {"percent": 80.0}})]  # once
    device._set_battery(79)
    host._send_status()
    assert sent(host) == [(None, {"battery": {"percent": 79.0}})]
