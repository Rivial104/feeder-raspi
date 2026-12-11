"""Incremental byte-by-byte frame parser. No I/O here."""

from __future__ import annotations

import struct
from dataclasses import dataclass

from feeder.protocol.frame import MAX_PAYLOAD, SOF, Frame, crc16


@dataclass
class ParserStats:
    frames: int = 0
    crc_errors: int = 0
    oversize: int = 0
    timeouts: int = 0
    discarded_bytes: int = 0


class FrameParser:
    """Feed raw bytes, get complete valid frames back."""

    def __init__(self, inter_byte_timeout: float = 0.05) -> None:
        self.inter_byte_timeout = inter_byte_timeout
        self.stats = ParserStats()
        self._buf = bytearray()
        self._last_time = 0.0

    def reset(self) -> None:
        """Drop any partially received frame."""
        self._buf.clear()

    def feed(self, data: bytes, now: float) -> list[Frame]:
        """Process a chunk received at monotonic time `now` (seconds)."""
        if self._buf and now - self._last_time > self.inter_byte_timeout:
            self._buf.clear()
            self.stats.timeouts += 1
        if data:
            self._last_time = now
        frames: list[Frame] = []
        buf = self._buf
        for byte in data:
            if not buf:
                if byte == SOF:
                    buf.append(byte)
                else:
                    self.stats.discarded_bytes += 1
                continue
            buf.append(byte)
            if len(buf) == 4 and buf[3] > MAX_PAYLOAD:
                self.stats.oversize += 1
                buf.clear()
            elif len(buf) >= 4 and len(buf) == 4 + buf[3] + 2:
                body = bytes(buf[1:-2])
                (crc,) = struct.unpack("<H", buf[-2:])
                if crc16(body) == crc:
                    frames.append(Frame(body[0], body[1], body[3:]))
                    self.stats.frames += 1
                else:
                    self.stats.crc_errors += 1
                buf.clear()
        return frames
