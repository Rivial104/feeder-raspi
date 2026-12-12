"""Typed commands (Raspi -> STM) and STATUS decoding (STM -> Raspi)."""

from __future__ import annotations

import datetime
import math
import struct
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import IntEnum
from typing import ClassVar

from feeder.protocol.frame import Frame, MsgType

STATUS_FORMAT = "<B3B9Bf4H"
STATUS_SIZE = 25
MAX_SEQUENCES = 10  # per portion: CMD_SET_REVOLUTION and the optional count in CMD_SPIN
MAX_UNJAM_SECONDS = 600

FeedTimes = tuple[datetime.time, datetime.time, datetime.time]


class ProtocolError(ValueError):
    """Malformed incoming data."""


class CommandValidationError(ValueError):
    """Invalid value in an outgoing command."""


class LogicState(IntEnum):
    WAITING = 0
    FEEDING = 1
    EMPTY = 2
    NO_HB = 3
    UNJAMMING = 4


class SpinDirection(IntEnum):
    FORWARD = 0  # dispense food
    REVERSE = 1  # e.g. to clear a jam


class NackCode(IntEnum):
    BAD_MESSAGE = 1
    BAD_VALUE = 2
    BUSY = 3


def _hms(t: datetime.time) -> bytes:
    return struct.pack("<3B", t.hour, t.minute, t.second)


def _time_from(h: int, m: int, s: int) -> datetime.time:
    try:
        return datetime.time(h, m, s)
    except ValueError as exc:
        raise ProtocolError(f"invalid time {h}:{m}:{s}") from exc


class Command(ABC):
    """Base for outgoing commands."""

    msg_type: ClassVar[MsgType]
    expects_reply: ClassVar[bool] = True
    idempotent: ClassVar[bool] = True

    @abstractmethod
    def payload(self) -> bytes: ...

    def validate(self) -> None:  # noqa: B027 - optional hook, default no-op
        """Raise CommandValidationError on bad values."""

    def to_frame(self, seq: int) -> Frame:
        self.validate()
        return Frame(int(self.msg_type), seq, self.payload())

    def describe(self) -> str:
        return self.msg_type.name.removeprefix("CMD_")


@dataclass(frozen=True)
class Heartbeat(Command):
    msg_type: ClassVar[MsgType] = MsgType.HEARTBEAT
    expects_reply: ClassVar[bool] = False

    def payload(self) -> bytes:
        return b""


@dataclass(frozen=True)
class TimeSync(Command):
    time: datetime.time

    msg_type: ClassVar[MsgType] = MsgType.TIME_SYNC

    def payload(self) -> bytes:
        return _hms(self.time)

    def describe(self) -> str:
        return f"TIME_SYNC {self.time:%H:%M:%S}"


@dataclass(frozen=True)
class Spin(Command):
    """One extra portion.

    ``sequences`` = 0 uses the STM's ``revolution``; 1-10 overrides it for this portion only.
    Forward: each sequence is 1/4 turn back + 1 full turn forward. Reverse: full turns back.
    """

    direction: SpinDirection = SpinDirection.FORWARD
    sequences: int = 0

    msg_type: ClassVar[MsgType] = MsgType.CMD_SPIN
    idempotent: ClassVar[bool] = False

    def validate(self) -> None:
        n = self.sequences
        if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= MAX_SEQUENCES:
            raise CommandValidationError(f"sequences must be 0-{MAX_SEQUENCES}, got {n!r}")

    def payload(self) -> bytes:
        # Missing fields mean forward / revolution, so send only what differs.
        if self.sequences:
            return bytes([int(self.direction), self.sequences])
        if self.direction is SpinDirection.REVERSE:
            return bytes([int(self.direction)])
        return b""

    def describe(self) -> str:
        text = "SPIN reverse" if self.direction is SpinDirection.REVERSE else "SPIN"
        return f"{text} n={self.sequences}" if self.sequences else text


@dataclass(frozen=True)
class Unjam(Command):
    """Repeat 1/3 turn back + 2/3 turn forward for ``seconds``.

    Aborts the running portion (not resumed); queued portions start afterwards. A new
    UNJAM while unjamming restarts the time; CMD_STOP ends it.
    """

    seconds: int

    msg_type: ClassVar[MsgType] = MsgType.CMD_UNJAM

    def validate(self) -> None:
        s = self.seconds
        if isinstance(s, bool) or not isinstance(s, int) or not 1 <= s <= MAX_UNJAM_SECONDS:
            raise CommandValidationError(f"unjam time must be 1-{MAX_UNJAM_SECONDS} s, got {s!r}")

    def payload(self) -> bytes:
        return struct.pack("<H", self.seconds)

    def describe(self) -> str:
        return f"UNJAM {self.seconds} s"


@dataclass(frozen=True)
class SetRevolution(Command):
    revolutions: float

    msg_type: ClassVar[MsgType] = MsgType.CMD_SET_REVOLUTION

    def validate(self) -> None:
        x = self.revolutions
        if not math.isfinite(x) or x != int(x) or not 1 <= x <= MAX_SEQUENCES:
            raise CommandValidationError(
                f"revolution must be a whole number 1-{MAX_SEQUENCES}, got {x}"
            )

    def payload(self) -> bytes:
        return struct.pack("<f", self.revolutions)

    def describe(self) -> str:
        return f"SET_REVOLUTION {self.revolutions:g}"


@dataclass(frozen=True)
class SetFeedTimes(Command):
    times: FeedTimes

    msg_type: ClassVar[MsgType] = MsgType.CMD_SET_FEED_TIMES

    def validate(self) -> None:
        if len(self.times) != 3:
            raise CommandValidationError(f"expected 3 feed times, got {len(self.times)}")

    def payload(self) -> bytes:
        self.validate()
        return b"".join(_hms(t) for t in self.times)

    def describe(self) -> str:
        return "SET_FEED_TIMES " + " ".join(f"{t:%H:%M:%S}" for t in self.times)


@dataclass(frozen=True)
class Stop(Command):
    msg_type: ClassVar[MsgType] = MsgType.CMD_STOP

    def payload(self) -> bytes:
        return b""


@dataclass(frozen=True)
class StatusMessage:
    seq: int
    logic_state: LogicState
    time: datetime.time
    feed_times: FeedTimes
    revolution: float
    sensors_mm: tuple[int, int, int, int]

    @classmethod
    def from_frame(cls, frame: Frame) -> StatusMessage:
        if frame.type != MsgType.STATUS:
            raise ProtocolError(f"not a STATUS frame: type {frame.type}")
        if len(frame.payload) != STATUS_SIZE:
            raise ProtocolError(f"STATUS payload must be {STATUS_SIZE} B, got {len(frame.payload)}")
        v = struct.unpack(STATUS_FORMAT, frame.payload)
        try:
            state = LogicState(v[0])
        except ValueError as exc:
            raise ProtocolError(f"unknown logic_state {v[0]}") from exc
        feed = (
            _time_from(*v[4:7]),
            _time_from(*v[7:10]),
            _time_from(*v[10:13]),
        )
        return cls(
            seq=frame.seq,
            logic_state=state,
            time=_time_from(*v[1:4]),
            feed_times=feed,
            revolution=v[13],
            sensors_mm=(v[14], v[15], v[16], v[17]),
        )

    def encode_payload(self) -> bytes:
        flat = [b for t in self.feed_times for b in (t.hour, t.minute, t.second)]
        return struct.pack(
            STATUS_FORMAT,
            int(self.logic_state),
            self.time.hour,
            self.time.minute,
            self.time.second,
            *flat,
            self.revolution,
            *self.sensors_mm,
        )

    def to_frame(self) -> Frame:
        return Frame(int(MsgType.STATUS), self.seq, self.encode_payload())


def parse_nack_code(frame: Frame) -> int:
    """Return the raw error code of a NACK frame."""
    if frame.type != MsgType.NACK:
        raise ProtocolError(f"not a NACK frame: type {frame.type}")
    if len(frame.payload) != 1:
        raise ProtocolError(f"NACK payload must be 1 B, got {len(frame.payload)}")
    return frame.payload[0]
