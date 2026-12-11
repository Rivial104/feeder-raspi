from __future__ import annotations

from feeder.protocol.frame import Frame
from feeder.protocol.parser import FrameParser

GOOD = Frame(10, 4).encode()
GOOD2 = Frame(11, 5, b"\x01\x02\x03\x04").encode()


def test_garbage_before_sof() -> None:
    p = FrameParser()
    out = p.feed(b"\x01\x02\x03" + GOOD, 0.0)
    assert out == [Frame(10, 4)]
    assert p.stats.discarded_bytes == 3
    assert p.stats.frames == 1


def test_oversize_len() -> None:
    p = FrameParser()
    out = p.feed(bytes([0xAA, 0x01, 0x00, 33]) + GOOD, 0.0)
    assert out == [Frame(10, 4)]
    assert p.stats.oversize == 1


def test_bad_crc_then_valid() -> None:
    p = FrameParser()
    bad = bytearray(GOOD2)
    bad[-1] ^= 0xFF
    out = p.feed(bytes(bad) + GOOD, 0.0)
    assert out == [Frame(10, 4)]
    assert p.stats.crc_errors == 1


def test_byte_by_byte() -> None:
    p = FrameParser()
    out: list[Frame] = []
    for i, b in enumerate(GOOD2):
        out += p.feed(bytes([b]), i * 0.001)
    assert out == [Frame(11, 5, b"\x01\x02\x03\x04")]


def test_two_frames_one_chunk() -> None:
    out = FrameParser().feed(GOOD + GOOD2, 0.0)
    assert out == [Frame(10, 4), Frame(11, 5, b"\x01\x02\x03\x04")]


def test_timeout_drops_partial() -> None:
    p = FrameParser()
    assert p.feed(GOOD2[:4], 0.0) == []
    out = p.feed(GOOD, 0.2)
    assert out == [Frame(10, 4)]
    assert p.stats.timeouts == 1


def test_no_timeout_within_limit() -> None:
    p = FrameParser()
    p.feed(GOOD2[:4], 0.0)
    assert p.feed(GOOD2[4:], 0.04) == [Frame(11, 5, b"\x01\x02\x03\x04")]
    assert p.stats.timeouts == 0


def test_reset() -> None:
    p = FrameParser()
    p.feed(GOOD2[:4], 0.0)
    p.reset()
    assert p.feed(GOOD, 0.01) == [Frame(10, 4)]
