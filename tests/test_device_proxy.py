"""DeviceProxy RPC client: request ids, timeouts (no worker process needed)."""

import logging
import multiprocessing
import queue
import time

import pytest

from src.backend.device_proxy import DeviceProxy
from src.plugins.devices.base_device import SampleBlock
from tests.helpers import fake_spec, wait_until


class FakeConnection:
    """Stands in for the worker's end of the control pipe."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    def send(self, message):
        self.sent.append(message)

    def poll(self, timeout):
        if self.replies:
            return True
        time.sleep(timeout)
        return False

    def recv(self):
        return self.replies.pop(0)

    def close(self):
        pass


@pytest.fixture
def proxy():
    device = DeviceProxy(fake_spec("P"), multiprocessing.get_context("spawn"), queue.Queue(), logging.INFO)
    device._connected = True
    return device


def test_requests_carry_ids_and_late_replies_are_dropped(proxy, caplog):
    proxy._conn = FakeConnection([(0, True, "late reply to an earlier call"), (1, True, "the answer")])
    assert proxy._rpc("connect", None, 5.0) == "the answer"
    assert proxy._conn.sent == [(1, "connect", None)]
    assert "dropping a late reply" in caplog.text


def test_a_failed_call_is_reported(proxy):
    proxy._conn = FakeConnection([(1, False, "RuntimeError('boom')")])
    with pytest.raises(RuntimeError, match="RPC calibrate failed: RuntimeError"):
        proxy._rpc("calibrate", None, 5.0)


def test_no_reply_in_time_ends_the_worker(proxy, caplog):
    proxy._conn = FakeConnection([])
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="connect timed out after 0 s"):
        proxy._rpc("connect", None, 0.3)
    assert time.monotonic() - started < 2.0
    assert proxy._conn is None and not proxy.is_connected()  # ended: a new connect starts afresh
    assert "did not finish within 0 s; ending the device worker" in caplog.text


def test_a_pump_that_ended_by_itself_can_be_started_again(proxy):
    class ClosedQueue:
        def get(self, timeout):
            raise OSError("queue closed")

    proxy._data_queue = ClosedQueue()
    proxy._start_pump()
    first = proxy._pump_thread
    assert wait_until(lambda: not first.is_alive(), timeout=5)
    assert proxy._pump_running is False  # not stuck as "running"
    proxy._start_pump()  # e.g. after a soft restore
    assert proxy._pump_thread is not first
    proxy._stop_pump()


def test_timeouts_come_from_the_plugin():
    spec = fake_spec("P", call_timeouts_s={"connect": 7.0})
    device = DeviceProxy(spec, multiprocessing.get_context("spawn"), queue.Queue(), logging.INFO)
    assert device._timeout("connect") == 7.0
    assert device._timeout("calibrate") == 600.0  # the default


def test_the_pump_queues_blocks_whole_and_counts_their_samples(proxy):
    block = SampleBlock.of([0.0, 1.0, 2.0], [[0.0, 1.0], [1.0, 2.0], [2.0, 3.0]])
    single = {"timestamp": 3.0, "data": [3.0, 4.0]}
    tail = SampleBlock.of([4.0, 5.0], [[4.0, 5.0], [5.0, 6.0]])
    proxy._data_queue = queue.Queue()
    proxy._data_queue.put(("DATA", block))
    proxy._data_queue.put(("DATA", [single, tail]))  # samples the worker could not join
    proxy._data_queue.put(("UNKNOWN", block))  # not a stream of this device: ignored
    stream = proxy._add_stream("DATA")  # normally from the worker's stream info
    proxy._start_pump()
    assert wait_until(lambda: stream.get_sample_count() == 6, timeout=5)
    proxy._stop_pump()

    items = [stream.get_data_queue().get_nowait() for _ in range(stream.get_data_queue().qsize())]
    assert items[0] is block and items[1] == single and items[2] is tail
    assert SampleBlock.from_items(items).rows() == [[float(k), float(k), k + 1.0] for k in range(6)]


def test_the_pump_takes_status_messages(proxy):
    proxy._data_queue = queue.Queue()
    proxy._data_queue.put((None, {"battery": {"percent": 64.0, "charging": False}}))
    proxy._start_pump()
    assert wait_until(lambda: proxy.get_battery() == {"percent": 64.0, "charging": False}, timeout=5)
    proxy._stop_pump()
