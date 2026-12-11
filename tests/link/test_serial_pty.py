"""Real SerialTransport talking to the simulator over a pseudo-terminal."""

from __future__ import annotations

import asyncio
import sys

import pytest

from feeder.core.events import EventBus
from feeder.link.serial_transport import SerialTransport
from feeder.link.stm_link import StmLink
from feeder.protocol.messages import Spin
from feeder.sim.pty_runner import PtySimulator
from feeder.sim.stm_simulator import StmSimulator

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs a Linux pty")


async def test_spin_over_pty():
    runner = PtySimulator(StmSimulator(status_interval=0.05))
    path = await runner.start()
    link = StmLink(
        SerialTransport(path),
        EventBus(),
        reply_timeout=0.3,
        heartbeat_interval=10.0,
        watchdog_interval=0.05,
    )
    try:
        await link.start()
        result = await link.send(Spin())
        assert result.ok
        assert runner.simulator.portions_started == 1
        for _ in range(40):
            if link.stats.status_rx >= 2:
                break
            await asyncio.sleep(0.05)
        assert link.stats.status_rx >= 2
        assert link.last_status is not None
    finally:
        await link.stop()
        await runner.stop()
