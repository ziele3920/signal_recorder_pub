"""DT9800 sample conversion without a board: values, decimation, timestamps, blocks."""

import numpy as np

from src.plugins.devices.base_device import SampleBlock
from src.plugins.devices.dt9800 import oldaapi as ol
from src.plugins.devices.dt9800.dt9800 import DT9800
from src.plugins.devices.timebase import TimebaseReconstructor


def channel(number, name, fs):
    return {"input": number, "name": name, "min_v": -10.0, "max_v": 10.0,
            "min_value": -10.0, "max_value": 10.0, "fs": fs}


def started_board(encoding=ol.OL_ENC_BINARY):
    """A DT9800 as after connect + start, as far as _process_frames is concerned."""
    device = DT9800("DT", channels=[channel(0, "FAST", 1000.0), channel(1, "SLOW", 250.0)])
    device._encoding = encoding
    device._bits = 16
    for cfg in device.channels:
        cfg.scale, cfg.offset = 0.5, -1.0
    device._timebase = TimebaseReconstructor(device.master_fs, estimate_rate=False)
    return device


def frames(first, count):
    """``count`` interleaved frames: code ``k`` on FAST, ``100 + k`` on SLOW."""
    return np.array([[k, 100 + k] for k in range(first, first + count)], dtype=np.uint16)


def queued(stream):
    data_queue = stream.get_data_queue()
    return [data_queue.get_nowait() for _ in range(data_queue.qsize())]


def test_each_buffer_becomes_one_block_per_channel():
    device = started_board()
    device._process_frames(frames(0, 10), t_done=50.0)
    device._process_frames(frames(10, 6), t_done=50.006)

    fast, slow = device.get_stream("FAST"), device.get_stream("SLOW")
    fast_items, slow_items = queued(fast), queued(slow)
    assert len(fast_items) == 2 and all(isinstance(item, SampleBlock) for item in fast_items)
    fast_rows = SampleBlock.from_items(fast_items).rows()
    assert [value for _, value in fast_rows] == [k * 0.5 - 1.0 for k in range(16)]
    assert np.allclose(np.diff([t for t, _ in fast_rows]), 1 / 1000)
    # SLOW keeps the frames whose absolute index is a multiple of 4, across buffers.
    slow_rows = SampleBlock.from_items(slow_items).rows()
    assert [value for _, value in slow_rows] == [(100 + k) * 0.5 - 1.0 for k in (0, 4, 8, 12)]
    assert [t for t, _ in slow_rows] == [fast_rows[k][0] for k in (0, 4, 8, 12)]
    assert fast.get_sample_count() == 16 and slow.get_sample_count() == 4


def test_a_buffer_without_a_kept_frame_queues_nothing():
    device = started_board()
    device._process_frames(frames(0, 1), t_done=10.0)  # frame 0: kept on SLOW
    device._process_frames(frames(1, 2), t_done=10.002)  # frames 1-2: none kept
    assert len(queued(device.get_stream("SLOW"))) == 1
    assert device.get_stream("SLOW").get_sample_count() == 1


def test_twos_complement_codes_are_signed():
    device = started_board(ol.OL_ENC_2SCOMP)
    codes = np.array([[0, 0], [32767, 0], [32768, 0], [65535, 0]], dtype=np.uint16)
    device._process_frames(codes, t_done=1.0)
    rows = SampleBlock.from_items(queued(device.get_stream("FAST"))).rows()
    assert [value for _, value in rows] == [c * 0.5 - 1.0 for c in (0, 32767, -32768, -1)]


def test_device_info_after_connect():
    device = started_board(ol.OL_ENC_2SCOMP)
    device.board_name = "DT9803(00)"  # the board connect opened
    device._range_v = (-10.0, 10.0)
    device.channels[1].gain = 2.0
    assert device.get_device_info() == {
        "manufacturer": "Data Translation", "model": "DT9800", "board": "DT9803(00)",
        "channel_type": "single_ended", "rate_per_channel_hz": 1000.0, "resolution_bits": 16,
        "encoding": "2's complement", "input_range_v": [-10.0, 10.0], "gains": {"FAST": 1.0, "SLOW": 2.0},
    }
