"""Binary frame: SOF TYPE SEQ LEN PAYLOAD CRC16-LE. No I/O here."""

from __future__ import annotations

import binascii
import struct
from dataclasses import dataclass
from enum import IntEnum

SOF = 0xAA
MAX_PAYLOAD = 32


class MsgType(IntEnum):
    HEARTBEAT = 0
    STATUS = 1
    ACK = 2
    NACK = 3
    TIME_SYNC = 4
    CMD_SPIN = 10
    CMD_SET_REVOLUTION = 11
    CMD_SET_FEED_TIMES = 12
    CMD_STOP = 13
    CMD_UNJAM = 14


def crc16(data: bytes) -> int:
    """CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF)."""
    return binascii.crc_hqx(data, 0xFFFF)


@dataclass(frozen=True)
class Frame:
    """One protocol frame. `type` stays a plain int so unknown types can be carried."""

    type: int
    seq: int
    payload: bytes = b""

    def __post_init__(self) -> None:
        if not 0 <= self.type <= 255:
            raise ValueError(f"frame type out of range: {self.type}")
        if not 0 <= self.seq <= 255:
            raise ValueError(f"frame seq out of range: {self.seq}")
        if len(self.payload) > MAX_PAYLOAD:
            raise ValueError(f"payload too long: {len(self.payload)} > {MAX_PAYLOAD}")

    def encode(self) -> bytes:
        body = bytes([self.type, self.seq, len(self.payload)]) + self.payload
        return bytes([SOF]) + body + struct.pack("<H", crc16(body))
