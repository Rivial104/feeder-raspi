"""Byte transport between the Raspberry Pi and the STM32."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable

# Called on the event loop thread with received bytes and the monotonic time they arrived.
BytesCallback = Callable[[bytes, float], None]


class TransportError(OSError):
    """The transport cannot send right now (port closed, reconnecting, ...)."""


class Transport(ABC):
    """A full-duplex byte pipe. Implementations deliver received bytes on the loop thread."""

    name: str = "transport"

    @abstractmethod
    async def open(self, on_bytes: BytesCallback) -> None:
        """Open the pipe; from now on received bytes go to ``on_bytes``."""

    @abstractmethod
    async def close(self) -> None:
        """Close the pipe. No callbacks are made after this returns."""

    @abstractmethod
    async def write(self, data: bytes) -> None:
        """Send one complete frame in a single write. Raises TransportError when closed."""

    @property
    @abstractmethod
    def is_open(self) -> bool: ...
