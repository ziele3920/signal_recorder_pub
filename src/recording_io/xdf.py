"""XDF, the Extensible Data Format of Lab Streaming Layer (LabRecorder's files): its chunks.

Specification: https://github.com/sccn/xdf/wiki/Specifications. A file is ``XDF:`` and then
chunks: ``[varlen length][tag uint16][content]``, the length counting the tag and content.
Little-endian throughout; a *varlen* integer is one byte saying how many bytes follow
(1, 4 or 8), then the integer. Plain Python + numpy, shared by the recorder's XDF writer and
the readers: writing chunks, and reading them (``scan`` finds every chunk without decoding
samples; ``decode_numeric`` / ``decode_strings`` decode a samples chunk).
"""
from __future__ import annotations

import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import numpy as np

MAGIC = b"XDF:"

# Chunk tags.
FILE_HEADER = 1
STREAM_HEADER = 2
SAMPLES = 3
CLOCK_OFFSET = 4
BOUNDARY = 5
STREAM_FOOTER = 6

# Content of a boundary chunk: readers scan for it to go on after a damaged part of a file.
BOUNDARY_UUID = bytes([0x43, 0xA5, 0x46, 0xDC, 0xCB, 0xF5, 0x41, 0x0F,
                       0xB3, 0x0E, 0xD5, 0x46, 0x73, 0x83, 0xCB, 0xE4])

# Channel formats with their numpy type (all values of a stream have one format).
NUMERIC_FORMATS = {
    "float32": "<f4", "double64": "<f8", "int8": "<i1", "int16": "<i2", "int32": "<i4", "int64": "<i8",
}
STRING = "string"
_VARLEN_WIDTHS = {1: "<B", 4: "<I", 8: "<Q"}


# ── writing ──────────────────────────────────────────────────────────────────


def varlen(value: int) -> bytes:
    """A variable-length unsigned integer."""
    if value < 0:
        raise ValueError("varlen integers are unsigned")
    if value < 1 << 8:
        return b"\x01" + struct.pack("<B", value)
    if value < 1 << 32:
        return b"\x04" + struct.pack("<I", value)
    return b"\x08" + struct.pack("<Q", value)


def chunk(tag: int, content: bytes) -> bytes:
    return varlen(2 + len(content)) + struct.pack("<H", tag) + content


def xml_text(root: ET.Element) -> bytes:
    return b'<?xml version="1.0"?>' + ET.tostring(root, encoding="utf-8")


def info_element(fields: dict, desc: ET.Element | None = None) -> ET.Element:
    """``<info>`` with one child per field (in order) and an optional ``<desc>``."""
    root = ET.Element("info")
    for name, value in fields.items():
        ET.SubElement(root, name).text = "" if value is None else str(value)
    if desc is not None:
        root.append(desc)
    return root


def file_header(fields: dict) -> bytes:
    return chunk(FILE_HEADER, xml_text(info_element({"version": "1.0", **fields})))


def stream_header(stream_id: int, root: ET.Element) -> bytes:
    return chunk(STREAM_HEADER, struct.pack("<I", stream_id) + xml_text(root))


def stream_footer(stream_id: int, first: float | None, last: float | None, count: int) -> bytes:
    root = info_element({
        "first_timestamp": "" if first is None else repr(float(first)),
        "last_timestamp": "" if last is None else repr(float(last)),
        "sample_count": count,
    })
    ET.SubElement(root, "clock_offsets")
    return chunk(STREAM_FOOTER, struct.pack("<I", stream_id) + xml_text(root))


def boundary() -> bytes:
    return chunk(BOUNDARY, BOUNDARY_UUID)


def numeric_samples(stream_id: int, times: np.ndarray, values: np.ndarray, channel_format: str) -> bytes:
    """A samples chunk: ``values`` (n, channels) in ``channel_format``, each with its time stamp."""
    values = np.asarray(values)
    count, channels = values.shape
    records = np.empty(count, dtype=[("flag", "u1"), ("time", "<f8"),
                                     ("values", NUMERIC_FORMATS[channel_format], (channels,))])
    records["flag"] = 8  # a time stamp of 8 bytes follows
    records["time"] = times
    records["values"] = values
    return chunk(SAMPLES, struct.pack("<I", stream_id) + varlen(count) + records.tobytes())


def string_samples(stream_id: int, times, rows: list[list[str]]) -> bytes:
    """A samples chunk of a string stream: each row's values as UTF-8, with its time stamp."""
    parts = [struct.pack("<I", stream_id), varlen(len(rows))]
    for time, row in zip(times, rows):
        parts.append(b"\x08" + struct.pack("<d", float(time)))
        for value in row:
            data = str(value).encode("utf-8")
            parts.append(varlen(len(data)) + data)
    return chunk(SAMPLES, b"".join(parts))


# ── reading ──────────────────────────────────────────────────────────────────


@dataclass
class ScannedStream:
    """What a scan found of one stream: its header and footer (``<info>``) and where its samples are."""

    stream_id: int
    header: ET.Element | None = None
    footer: ET.Element | None = None
    chunks: list[tuple[int, int]] = field(default_factory=list)  # (offset after the stream id, length)

    def field(self, name: str, default: str = "") -> str:
        node = self.header.find(name) if self.header is not None else None
        return (node.text or "").strip() if node is not None and node.text else default

    @property
    def name(self) -> str:
        return self.field("name")

    @property
    def type(self) -> str:
        return self.field("type")

    @property
    def channel_format(self) -> str:
        return self.field("channel_format", "float32")

    @property
    def channel_count(self) -> int:
        try:
            return int(self.field("channel_count", "0"))
        except ValueError:
            return 0

    @property
    def nominal_srate(self) -> float:
        try:
            return float(self.field("nominal_srate", "0"))
        except ValueError:
            return 0.0

    def channels(self) -> list[dict[str, str]]:
        """``desc/channels/channel`` as dicts of their children's text (e.g. label, unit)."""
        if self.header is None:
            return []
        return [{child.tag: (child.text or "").strip() for child in channel}
                for channel in self.header.findall("desc/channels/channel")]

    def footer_field(self, name: str) -> str | None:
        node = self.footer.find(name) if self.footer is not None else None
        return (node.text or "").strip() if node is not None and node.text else None


@dataclass
class ScannedFile:
    header: ET.Element | None
    streams: dict[int, ScannedStream]
    problems: list[str]  # for people: a damaged part skipped, the file ending early


def _parse_xml(data: bytes) -> ET.Element | None:
    try:
        return ET.fromstring(data.decode("utf-8", "replace"))
    except ET.ParseError:
        return None


def _read_varlen(handle) -> int:
    size = handle.read(1)
    if not size:
        raise EOFError
    width = _VARLEN_WIDTHS.get(size[0])
    data = handle.read(struct.calcsize(width)) if width else b""
    if width is None or len(data) != struct.calcsize(width):
        raise ValueError("not a variable-length integer")
    return struct.unpack(width, data)[0]


def _varlen_at(data, offset: int) -> tuple[int, int]:
    width = _VARLEN_WIDTHS.get(data[offset]) if offset < len(data) else None
    if width is None:
        raise ValueError("not a variable-length integer")
    end = offset + 1 + struct.calcsize(width)
    return struct.unpack(width, bytes(data[offset + 1:end]))[0], end


def is_xdf(path) -> bool:
    try:
        with open(path, "rb") as handle:
            return handle.read(4) == MAGIC
    except OSError:
        return False


def scan(path) -> ScannedFile:
    """Every chunk's place, without decoding samples. A damaged part is skipped up to the next
    boundary chunk; a file cut short (e.g. its writer crashed) is read up to its last whole chunk."""
    streams: dict[int, ScannedStream] = {}
    header, problems = None, []
    with open(path, "rb") as handle:
        if handle.read(4) != MAGIC:
            raise ValueError("not an XDF file")
        size = handle.seek(0, 2)
        handle.seek(4)
        while True:
            start = handle.tell()
            try:
                length = _read_varlen(handle)
            except EOFError:
                break
            except ValueError:
                length = -1
            tag = 0
            if length >= 2 and handle.tell() + 2 <= size:
                tag = struct.unpack("<H", handle.read(2))[0]
            if length < 2 or not FILE_HEADER <= tag <= STREAM_FOOTER:
                if handle.tell() >= size and length > 0:  # only the start of a chunk was written
                    problems.append(_CUT_SHORT)
                    break
                if _skip_to_boundary(handle, start + 1):
                    problems.append("A damaged part of the file was skipped.")
                    continue
                break
            content_length = length - 2
            if handle.tell() + content_length > size:
                problems.append(_CUT_SHORT)
                break
            stream_id = None
            if tag in (STREAM_HEADER, SAMPLES, CLOCK_OFFSET, STREAM_FOOTER):
                stream_id = struct.unpack("<I", handle.read(4))[0]
                content_length -= 4
                entry = streams.setdefault(stream_id, ScannedStream(stream_id))
            if tag == FILE_HEADER:
                header = _parse_xml(handle.read(content_length))
            elif tag == STREAM_HEADER:
                entry.header = _parse_xml(handle.read(content_length))
            elif tag == STREAM_FOOTER:
                entry.footer = _parse_xml(handle.read(content_length))
            elif tag == SAMPLES:
                entry.chunks.append((handle.tell(), content_length))
                handle.seek(content_length, 1)
            else:
                handle.seek(content_length, 1)
    return ScannedFile(header, streams, problems)


_CUT_SHORT = "The file ends in the middle of a chunk (it was not closed): the last moments are missing."


def _skip_to_boundary(handle, offset: int) -> bool:
    """Move to just after the next boundary chunk's content from ``offset``; False if there is none."""
    handle.seek(offset)
    tail = b""
    while True:
        block = handle.read(1 << 20)
        if not block:
            return False
        data = tail + block
        found = data.find(BOUNDARY_UUID)
        if found >= 0:
            handle.seek(handle.tell() - len(data) + found + len(BOUNDARY_UUID))
            return True
        tail = data[-(len(BOUNDARY_UUID) - 1):]


def decode_numeric(content: bytes, channels: int, channel_format: str, srate: float,
                   last_time: float) -> tuple[np.ndarray, np.ndarray]:
    """A samples chunk's content (after the stream id): time stamps (n,) and values (n, channels).
    Samples without a time stamp follow the previous one by 1 / ``srate``."""
    count, offset = _varlen_at(content, 0)
    dtype = np.dtype(NUMERIC_FORMATS[channel_format])
    with_times = np.dtype([("flag", "u1"), ("time", "<f8"), ("values", dtype, (channels,))])
    body = memoryview(content)[offset:]
    if len(body) == count * with_times.itemsize:
        records = np.frombuffer(body, dtype=with_times, count=count)
        if np.all(records["flag"] == 8):
            return records["time"].astype(np.float64), records["values"].reshape(count, channels)
    times, values = np.empty(count), np.empty((count, channels), dtype=dtype)
    step, position = (1.0 / srate if srate > 0 else 0.0), 0
    for index in range(count):
        if body[position] == 8:
            last_time = struct.unpack_from("<d", body, position + 1)[0]
            position += 9
        else:
            last_time += step
            position += 1
        times[index] = last_time
        values[index] = np.frombuffer(body, dtype=dtype, count=channels, offset=position)
        position += channels * dtype.itemsize
    return times, values


def decode_strings(content: bytes, channels: int, srate: float,
                   last_time: float) -> tuple[list[float], list[list[str]]]:
    """A string stream's samples chunk (after the stream id): time stamps and rows of text."""
    count, position = _varlen_at(content, 0)
    times, rows, step = [], [], (1.0 / srate if srate > 0 else 0.0)
    for _ in range(count):
        if content[position] == 8:
            last_time = struct.unpack_from("<d", content, position + 1)[0]
            position += 9
        else:
            last_time += step
            position += 1
        row = []
        for _ in range(channels):
            length, position = _varlen_at(content, position)
            row.append(bytes(content[position:position + length]).decode("utf-8", "replace"))
            position += length
        times.append(last_time)
        rows.append(row)
    return times, rows


def read_chunks(path, stream: ScannedStream, progress=None):
    """Each samples chunk's content of ``stream``, in order (``progress(fraction)`` after each)."""
    with open(path, "rb") as handle:
        total = max(1, len(stream.chunks))
        for index, (offset, length) in enumerate(stream.chunks):
            handle.seek(offset)
            yield handle.read(length)
            if progress is not None:
                progress((index + 1) / total)


def read_strings(path, stream: ScannedStream) -> tuple[list[float], list[list[str]]]:
    """Every sample of a string stream."""
    times, rows, last = [], [], 0.0
    for content in read_chunks(path, stream):
        chunk_times, chunk_rows = decode_strings(content, stream.channel_count, stream.nominal_srate, last)
        times += chunk_times
        rows += chunk_rows
        if chunk_times:
            last = chunk_times[-1]
    return times, rows
