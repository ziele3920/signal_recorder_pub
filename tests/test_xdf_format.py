"""The XDF chunk encoding (src/recording_io/xdf.py), checked byte by byte and with pyxdf."""

import struct

import numpy as np
import pytest

from src.recording_io import xdf


@pytest.mark.parametrize("value, encoded", [
    (0, b"\x01\x00"), (255, b"\x01\xff"), (256, b"\x04" + struct.pack("<I", 256)),
    (1 << 32, b"\x08" + struct.pack("<Q", 1 << 32)),
])
def test_variable_length_integers(value, encoded):
    assert xdf.varlen(value) == encoded


def test_a_chunk_counts_its_tag_and_content():
    assert xdf.chunk(xdf.BOUNDARY, xdf.BOUNDARY_UUID) == b"\x01\x12" + struct.pack("<H", 5) + xdf.BOUNDARY_UUID


def test_numeric_samples_layout():
    data = xdf.numeric_samples(7, np.array([1.5]), np.array([[2.0, 3.0]]), "float32")
    content = data[2 + 2:]  # varlen length (1 + 1 bytes), tag
    assert content == (struct.pack("<I", 7) + b"\x01\x01" + b"\x08" + struct.pack("<d", 1.5)
                       + struct.pack("<ff", 2.0, 3.0))


def test_string_samples_layout():
    data = xdf.string_samples(2, [4.0], [["ab", "é"]])
    content = data[4:]
    assert content == (struct.pack("<I", 2) + b"\x01\x01" + b"\x08" + struct.pack("<d", 4.0)
                       + b"\x01\x02ab" + b"\x01\x02" + "é".encode("utf-8"))


def test_pyxdf_reads_what_is_written(tmp_path):
    pyxdf = pytest.importorskip("pyxdf")
    header = xdf.info_element({"name": "S", "type": "T", "channel_count": 2, "nominal_srate": "100.0",
                               "channel_format": "float32"})
    markers = xdf.info_element({"name": "M", "type": "Markers", "channel_count": 1, "nominal_srate": "0.0",
                                "channel_format": "string"})
    times = np.arange(300) / 100.0
    values = np.column_stack([times, -times])
    path = tmp_path / "t.xdf"
    path.write_bytes(b"".join([
        xdf.MAGIC, xdf.file_header({"writer": "test"}), xdf.stream_header(1, header), xdf.stream_header(2, markers),
        xdf.numeric_samples(1, times, values, "float32"), xdf.boundary(),
        xdf.string_samples(2, [0.5, 1.5], [["start"], ["stop"]]),
        xdf.stream_footer(1, times[0], times[-1], 300), xdf.stream_footer(2, 0.5, 1.5, 2),
    ]))
    streams, file_header = pyxdf.load_xdf(str(path), synchronize_clocks=False, dejitter_timestamps=False)
    numeric, marker = sorted(streams, key=lambda s: s["info"]["name"][0])[::-1][1], None
    by_name = {s["info"]["name"][0]: s for s in streams}
    assert file_header["info"]["writer"] == ["test"]
    np.testing.assert_array_equal(by_name["S"]["time_stamps"], times)
    np.testing.assert_allclose(by_name["S"]["time_series"], values.astype(np.float32))
    assert by_name["M"]["time_series"] == [["start"], ["stop"]]
    assert by_name["S"]["footer"]["info"]["sample_count"] == ["300"]
