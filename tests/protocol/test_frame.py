from __future__ import annotations

import pytest

from feeder.protocol.frame import MAX_PAYLOAD, SOF, Frame, MsgType, crc16


def test_crc_vector() -> None:
    assert crc16(b"123456789") == 0x29B1


def test_encode_basic() -> None:
    assert Frame(MsgType.CMD_SPIN, 4).encode() == bytes.fromhex("AA0A040099C7")
    assert Frame(0, 1).encode()[0] == SOF


@pytest.mark.parametrize(
    ("type_", "seq", "payload"),
    [(-1, 0, b""), (256, 0, b""), (0, -1, b""), (0, 256, b""), (0, 0, b"x" * (MAX_PAYLOAD + 1))],
)
def test_invalid_frame(type_: int, seq: int, payload: bytes) -> None:
    with pytest.raises(ValueError):
        Frame(type_, seq, payload)


def test_max_payload_ok() -> None:
    assert len(Frame(1, 0, b"x" * MAX_PAYLOAD).encode()) == 4 + MAX_PAYLOAD + 2
