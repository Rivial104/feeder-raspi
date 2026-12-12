from __future__ import annotations

import datetime
import math

import pytest

from feeder.protocol.frame import Frame, MsgType
from feeder.protocol.messages import (
    Command,
    CommandValidationError,
    Heartbeat,
    LogicState,
    NackCode,
    ProtocolError,
    SetFeedTimes,
    SetRevolution,
    Spin,
    SpinDirection,
    StatusMessage,
    Stop,
    TimeSync,
    Unjam,
    parse_nack_code,
)
from feeder.protocol.parser import FrameParser

T = datetime.time

COMMAND_FRAMES: list[tuple[Command, int, str]] = [
    (Heartbeat(), 1, "AA 00 01 00 AD FF"),
    (TimeSync(T(12, 34, 56)), 2, "AA 04 02 03 0C 22 38 50 75"),
    (SetRevolution(2.0), 3, "AA 0B 03 04 00 00 00 40 C3 B5"),
    (Spin(), 4, "AA 0A 04 00 99 C7"),
    (Spin(SpinDirection.REVERSE), 5, "AA 0A 05 01 01 8B 24"),
    (Spin(SpinDirection.FORWARD, 3), 6, "AA 0A 06 02 00 03 38 2E"),
    (Spin(SpinDirection.REVERSE, 2), 7, "AA 0A 07 02 01 02 9C 7B"),
    (Unjam(60), 8, "AA 0E 08 02 3C 00 FF 75"),
    (
        SetFeedTimes((T(8), T(13), T(18))),
        5,
        "AA 0C 05 09 08 00 00 0D 00 00 12 00 00 3A 74",
    ),
    (Stop(), 6, "AA 0D 06 00 6B 24"),
]
REPLY_FRAMES = [
    (Frame(MsgType.ACK, 3), "AA 02 03 00 AF F7"),
    (Frame(MsgType.NACK, 7, b"\x02"), "AA 03 07 01 02 FF 89"),
]


@pytest.mark.parametrize(("cmd", "seq", "hexstr"), COMMAND_FRAMES)
def test_command_encoding_and_decoding(cmd: Command, seq: int, hexstr: str) -> None:
    raw = bytes.fromhex(hexstr)
    assert cmd.to_frame(seq).encode() == raw
    assert FrameParser().feed(raw, 0.0) == [cmd.to_frame(seq)]


@pytest.mark.parametrize(("frame", "hexstr"), REPLY_FRAMES)
def test_reply_frames(frame: Frame, hexstr: str) -> None:
    raw = bytes.fromhex(hexstr)
    assert frame.encode() == raw
    assert FrameParser().feed(raw, 0.0) == [frame]


def test_command_flags_and_describe() -> None:
    assert not Heartbeat.expects_reply
    assert not Spin.idempotent
    assert Stop.idempotent
    assert SetRevolution(2.0).describe() == "SET_REVOLUTION 2"
    assert (
        SetFeedTimes((T(8), T(13), T(18))).describe() == "SET_FEED_TIMES 08:00:00 13:00:00 18:00:00"
    )


@pytest.mark.parametrize("value", [0, -1, 10.5, math.nan, math.inf, -math.inf])
def test_set_revolution_invalid(value: float) -> None:
    with pytest.raises(CommandValidationError):
        SetRevolution(value).to_frame(0)


def test_set_revolution_boundary() -> None:
    assert SetRevolution(10.0).to_frame(0).payload == bytes.fromhex("00002041")


def test_set_feed_times_wrong_count() -> None:
    with pytest.raises(CommandValidationError):
        SetFeedTimes((T(8), T(9))).to_frame(0)  # type: ignore[arg-type]


def _status() -> StatusMessage:
    return StatusMessage(
        seq=9,
        logic_state=LogicState.FEEDING,
        time=T(12, 34, 56),
        feed_times=(T(8), T(13, 30), T(18, 0, 5)),
        revolution=1.5,
        sensors_mm=(1, 2, 300, 4095),
    )


def test_status_round_trip() -> None:
    msg = _status()
    assert len(msg.encode_payload()) == 25
    parsed = FrameParser().feed(msg.to_frame().encode(), 0.0)
    assert StatusMessage.from_frame(parsed[0]) == msg


def test_status_errors() -> None:
    good = _status().encode_payload()
    with pytest.raises(ProtocolError):
        StatusMessage.from_frame(Frame(MsgType.ACK, 0, good))
    with pytest.raises(ProtocolError):
        StatusMessage.from_frame(Frame(MsgType.STATUS, 0, good[:-1]))
    with pytest.raises(ProtocolError):
        StatusMessage.from_frame(Frame(MsgType.STATUS, 0, b"\x07" + good[1:]))
    for idx, val in [(1, 24), (2, 60), (3, 60), (4, 99)]:
        bad = bytearray(good)
        bad[idx] = val
        with pytest.raises(ProtocolError):
            StatusMessage.from_frame(Frame(MsgType.STATUS, 0, bytes(bad)))


def test_parse_nack_code() -> None:
    assert parse_nack_code(Frame(MsgType.NACK, 1, b"\x03")) == NackCode.BUSY
    assert parse_nack_code(Frame(MsgType.NACK, 1, b"\x63")) == 0x63
    with pytest.raises(ProtocolError):
        parse_nack_code(Frame(MsgType.ACK, 1))
    with pytest.raises(ProtocolError):
        parse_nack_code(Frame(MsgType.NACK, 1, b""))


def test_spin_direction_describe() -> None:
    assert Spin().describe() == "SPIN"
    assert Spin(SpinDirection.REVERSE).describe() == "SPIN reverse"
    assert Spin(SpinDirection.FORWARD, 3).describe() == "SPIN n=3"
    assert Spin(SpinDirection.REVERSE, 2).describe() == "SPIN reverse n=2"
    assert Spin().idempotent is False


@pytest.mark.parametrize("bad", [-1, 11, True, 1.0])
def test_spin_sequences_validated(bad) -> None:
    with pytest.raises(CommandValidationError):
        Spin(SpinDirection.FORWARD, bad).to_frame(1)


@pytest.mark.parametrize("bad", [0.0, 0.5, 1.5, 11.0, float("nan")])
def test_set_revolution_must_be_whole_1_to_10(bad) -> None:
    with pytest.raises(CommandValidationError):
        SetRevolution(bad).to_frame(1)


@pytest.mark.parametrize("bad", [0, 601, -1, True, 1.5])
def test_unjam_seconds_validated(bad) -> None:
    with pytest.raises(CommandValidationError):
        Unjam(bad).to_frame(1)


def test_unjam_describe_and_unjamming_state() -> None:
    assert Unjam(600).describe() == "UNJAM 600 s"
    assert Unjam(600).payload() == bytes([0x58, 0x02])
    assert LogicState(4) is LogicState.UNJAMMING
