"""In-memory transport connected to a simulated STM32 (development and tests)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

from feeder.link.transport import BytesCallback, Transport, TransportError


class SimulatedDevice(Protocol):
    """What SimTransport needs from a simulator. All calls happen on the loop thread."""

    def connect(self, to_host: Callable[[bytes], None]) -> None:
        """Register where the device sends its bytes."""

    def receive(self, data: bytes) -> None:
        """Bytes written by the host (the Raspberry Pi side)."""

    async def start(self) -> None: ...

    async def stop(self) -> None: ...


class SimTransport(Transport):
    """Owns the simulated device: starts it on open() and stops it on close()."""

    name = "sim"

    def __init__(self, device: SimulatedDevice) -> None:
        self.device = device
        self._on_bytes: BytesCallback | None = None

    @property
    def is_open(self) -> bool:
        return self._on_bytes is not None

    async def open(self, on_bytes: BytesCallback) -> None:
        self._on_bytes = on_bytes
        self.device.connect(self._to_host)
        await self.device.start()

    async def close(self) -> None:
        if self._on_bytes is not None:
            self._on_bytes = None
            await self.device.stop()

    async def write(self, data: bytes) -> None:
        if self._on_bytes is None:
            raise TransportError("simulated port is closed")
        self.device.receive(bytes(data))

    def _to_host(self, data: bytes) -> None:
        if self._on_bytes is not None:
            self._on_bytes(bytes(data), time.monotonic())
