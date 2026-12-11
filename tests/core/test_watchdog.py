import asyncio
import io
import logging
import time

from feeder.core.watchdog import LoopWatchdog


async def test_reports_a_blocked_loop_with_stacks_once(caplog, tmp_path):
    caplog.set_level(logging.WARNING, logger="feeder")
    out = (tmp_path / "stacks.txt").open("w+")
    dog = LoopWatchdog(threshold=0.2, interval=0.05, stream=out)
    await dog.start()
    try:
        time.sleep(0.6)  # noqa: ASYNC251 - block the event loop on purpose
        await asyncio.sleep(0.3)  # let it recover
    finally:
        await dog.stop()
    assert dog.stalls == 1
    assert "event loop blocked" in caplog.text
    assert "responsive again" in caplog.text
    out.flush()
    assert "test_reports_a_blocked_loop" in (tmp_path / "stacks.txt").read_text()


async def test_quiet_when_the_loop_is_healthy(caplog):
    caplog.set_level(logging.WARNING, logger="feeder")
    dog = LoopWatchdog(threshold=0.2, interval=0.05, stream=io.StringIO())
    await dog.start()
    await asyncio.sleep(0.4)
    await dog.stop()
    assert dog.stalls == 0
    assert caplog.text == ""
