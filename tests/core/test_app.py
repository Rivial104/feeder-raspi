import asyncio
import logging

import pytest

from feeder.app import Application
from feeder.core.lifecycle import Service
from feeder.settings import Settings


class Recorder(Service):
    def __init__(self, name, journal, fail_stop=False):
        self.name = name
        self.journal = journal
        self.fail_stop = fail_stop

    async def start(self):
        self.journal.append(f"start {self.name}")

    async def stop(self):
        self.journal.append(f"stop {self.name}")
        if self.fail_stop:
            raise RuntimeError("boom")


async def test_start_in_order_stop_in_reverse():
    journal = []
    app = Application(Settings(), [Recorder("a", journal), Recorder("b", journal, fail_stop=True)])
    task = asyncio.create_task(app.run())
    await asyncio.sleep(0)
    app.request_stop()
    await task
    # an exception in b.stop() must not prevent a.stop()
    assert journal == ["start a", "start b", "stop b", "stop a"]


async def test_failed_start_stops_already_started():
    journal = []

    class Broken(Recorder):
        async def start(self):
            raise RuntimeError("cannot start")

    app = Application(Settings(), [Recorder("a", journal), Broken("x", journal)])
    with pytest.raises(RuntimeError):
        await app.run()
    assert journal == ["start a", "stop a"]


async def test_sim_mode_link_comes_up(caplog):
    caplog.set_level(logging.INFO, logger="feeder")  # done by setup_logging in production
    from feeder.link.stm_link import LinkState
    from feeder.protocol.messages import Spin

    app = Application(Settings.load(simulate=True))
    await app.start()
    try:
        for _ in range(30):  # first STATUS within ~1 s
            if app.link.state is LinkState.CONNECTED:
                break
            await asyncio.sleep(0.1)
        assert app.link.state is LinkState.CONNECTED
        result = await app.link.send(Spin())
        assert result.ok
        assert any("SPIN" in e.message for e in app.event_log.recent())
    finally:
        await app.stop()
