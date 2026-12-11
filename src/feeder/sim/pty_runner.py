"""Run the STM simulator on a pseudo-terminal so the real SerialTransport can connect."""

from __future__ import annotations

import asyncio
import contextlib
import os
import tty

from feeder.sim.stm_simulator import StmSimulator


class PtySimulator:
    """Exposes a ``StmSimulator`` on a pty; ``start()`` returns the slave device path."""

    def __init__(self, simulator: StmSimulator | None = None) -> None:
        self.simulator = simulator or StmSimulator()
        self._master = -1
        self._slave = -1
        self._loop: asyncio.AbstractEventLoop | None = None

    async def start(self) -> str:
        self._loop = asyncio.get_running_loop()
        self._master, self._slave = os.openpty()
        tty.setraw(self._slave)
        os.set_blocking(self._master, False)
        self.simulator.connect(self._write)
        self._loop.add_reader(self._master, self._on_readable)
        await self.simulator.start()
        return os.ttyname(self._slave)

    async def stop(self) -> None:
        await self.simulator.stop()
        if self._loop is not None and self._master >= 0:
            self._loop.remove_reader(self._master)
        for fd in (self._master, self._slave):
            if fd >= 0:
                with contextlib.suppress(OSError):
                    os.close(fd)
        self._master = self._slave = -1

    def _on_readable(self) -> None:
        try:
            data = os.read(self._master, 4096)
        except (BlockingIOError, OSError):
            return
        if data:
            self.simulator.receive(data)

    def _write(self, data: bytes) -> None:
        if self._master < 0:
            return
        with contextlib.suppress(BlockingIOError, OSError):
            os.write(self._master, data)
