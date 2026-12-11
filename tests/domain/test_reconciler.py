import asyncio
import datetime as dt
import logging

import pytest

from feeder.core.events import EventBus, Topic
from feeder.domain.clock import FakeClock, SystemClock
from feeder.domain.config_store import ConfigStore, FeederConfig
from feeder.domain.reconciler import Reconciler, circular_distance
from feeder.link.sim_transport import SimTransport
from feeder.link.stm_link import CommandResult, Outcome, StmLink
from feeder.protocol.messages import (
    LogicState,
    SetFeedTimes,
    SetRevolution,
    StatusMessage,
    TimeSync,
)
from feeder.sim.stm_simulator import StmSimulator

T = dt.time
CONFIG = FeederConfig((T(8, 0), T(13, 0), T(18, 0)), 1.5)
ZERO = (T(0, 0), T(0, 0), T(0, 0))


class FakeSender:
    """Replies with the next scripted outcome (default ACK) and publishes like StmLink."""

    def __init__(self, bus):
        self.bus = bus
        self.sent = []
        self.outcomes = []

    async def send(self, command):
        self.sent.append(command)
        outcome, code = self.outcomes.pop(0) if self.outcomes else (Outcome.ACK, None)
        result = CommandResult(command, outcome, len(self.sent), 1, 0.0, code)
        self.bus.publish(Topic.COMMAND, result)
        return result

    def types(self):
        return [type(c) for c in self.sent]


class Rig:
    def __init__(self, tmp_path, now=dt.datetime(2026, 5, 4, 12, 0, 0), synchronized=True):
        self.bus = EventBus()
        self.clock = FakeClock(now, synchronized)
        self.store = ConfigStore(tmp_path / "config.json", self.bus, default=CONFIG)
        self.sender = FakeSender(self.bus)
        self.rec = Reconciler(self.sender, self.store, self.clock, self.bus)
        self.seq = 0

    def stm_now(self, offset=0.0):
        return (self.clock.now() + dt.timedelta(seconds=offset)).time().replace(microsecond=0)

    def status(self, *, feed_times=CONFIG.feed_times, revolution=1.5, time=None):
        self.seq += 1
        return StatusMessage(
            self.seq,
            LogicState.WAITING,
            self.stm_now() if time is None else time,
            feed_times,
            revolution,
            (100, 100, 100, 100),
        )

    async def feed(self, status):
        self.bus.publish(Topic.STATUS, status)
        await asyncio.sleep(0)
        if self.rec._task is not None:
            await self.rec._task

    async def sync_once(self):
        """Bring the rig to a state where the STM matches and was time-synced."""
        await self.feed(self.status())
        self.clock.advance(3)
        self.sender.sent.clear()


@pytest.fixture
async def rig(tmp_path):
    r = Rig(tmp_path)
    await r.rec.start()
    yield r
    await r.rec.stop()


def test_circular_distance():
    assert circular_distance(86399, 0) == 1
    assert circular_distance(0, 43200) == 43200
    assert circular_distance(100, 50) == 50


async def test_after_stm_reset_everything_is_sent_in_order(rig):
    await rig.feed(rig.status(feed_times=ZERO, revolution=1.0, time=T(0, 0, 5)))
    assert rig.sender.types() == [SetFeedTimes, SetRevolution, TimeSync]
    assert rig.sender.sent[0].times == CONFIG.feed_times
    assert rig.sender.sent[1].revolutions == 1.5
    assert rig.sender.sent[2].time == T(12, 0, 0)
    assert rig.rec.report()["feed_times"] == "pending"


async def test_matching_stm_sends_only_the_initial_time_sync(rig):
    await rig.feed(rig.status())
    assert rig.sender.types() == [TimeSync]  # TIME_SYNC at start (docs/raspi.md §6)
    rig.clock.advance(3)
    rig.sender.sent.clear()
    await rig.feed(rig.status())
    assert rig.sender.sent == []
    assert rig.rec.report() == {
        "feed_times": "ok",
        "revolution": "ok",
        "time": "ok",
        "in_sync": True,
    }


async def test_grace_period_after_ack(rig):
    await rig.sync_once()
    stale = rig.status(revolution=1.0)
    await rig.feed(stale)
    assert rig.sender.types() == [SetRevolution]
    rig.clock.advance(1)
    await rig.feed(rig.status(revolution=1.0))  # STATUS sent before the change applied
    assert rig.sender.types() == [SetRevolution]
    assert rig.rec.report()["revolution"] == "pending"
    rig.clock.advance(2)  # grace (2.5 s) is over and the STM still has the old value
    await rig.feed(rig.status(revolution=1.0))
    assert rig.sender.types() == [SetRevolution, SetRevolution]


async def test_revolution_tolerance(rig):
    await rig.sync_once()
    await rig.feed(rig.status(revolution=1.5004))
    assert rig.sender.sent == []


async def test_no_time_sync_without_ntp(tmp_path):
    rig = Rig(tmp_path, synchronized=False)
    await rig.rec.start()
    try:
        await rig.feed(rig.status(feed_times=ZERO, time=T(0, 0, 5)))
        assert rig.sender.types() == [SetFeedTimes]
        assert rig.rec.report()["time"] == "waiting_ntp"
        rig.clock.synchronized = True
        rig.clock.advance(3)
        await rig.feed(rig.status(time=T(0, 0, 8)))
        assert rig.sender.types() == [SetFeedTimes, TimeSync]
    finally:
        await rig.rec.stop()


async def test_time_drift_triggers_sync(rig):
    await rig.sync_once()
    await rig.feed(rig.status(time=rig.stm_now(-2)))  # within tolerance
    assert rig.sender.sent == []
    await rig.feed(rig.status(time=rig.stm_now(-5)))
    assert rig.sender.types() == [TimeSync]


async def test_drift_across_midnight_is_small(tmp_path):
    rig = Rig(tmp_path, now=dt.datetime(2026, 5, 3, 23, 59, 57))
    await rig.rec.start()
    try:
        await rig.sync_once()  # now 00:00:00
        await rig.feed(rig.status(time=T(23, 59, 59)))
        assert rig.sender.sent == []
    finally:
        await rig.rec.stop()


async def test_hourly_resync(rig):
    await rig.sync_once()
    rig.clock.advance(4200)  # 13:10:03, away from the 13:00 feed time
    await rig.feed(rig.status())
    assert rig.sender.types() == [TimeSync]
    assert rig.rec.report()["time"] == "ok"  # the clock was right all along


async def test_guard_window_defers_time_sync(tmp_path):
    rig = Rig(tmp_path, now=dt.datetime(2026, 5, 4, 7, 58, 0))
    await rig.rec.start()
    try:
        await rig.sync_once()  # 07:58:00, synced
        rig.clock.advance(67)  # 07:59:10, STM 07:59:00
        await rig.feed(rig.status(time=rig.stm_now(-10)))  # STM 10 s late
        assert rig.sender.sent == []
        assert rig.rec.report()["time"] == "guard"
        rig.clock.advance(110)  # 08:01:00, STM 08:00:50: within 60 s after 08:00
        await rig.feed(rig.status(time=rig.stm_now(-10)))
        assert rig.sender.sent == []
        rig.clock.advance(15)  # 08:01:15 (STM 08:01:05): outside the window
        await rig.feed(rig.status(time=rig.stm_now(-10)))
        assert rig.sender.types() == [TimeSync]
    finally:
        await rig.rec.stop()


async def test_guard_window_checks_the_stm_clock_too(tmp_path):
    rig = Rig(tmp_path, now=dt.datetime(2026, 5, 4, 8, 5, 0))
    await rig.rec.start()
    try:
        await rig.sync_once()
        # STM is 5 minutes late and is now at 08:00:30: a sync would repeat the feeding
        await rig.feed(rig.status(time=rig.stm_now(-270)))
        assert rig.sender.sent == []
        assert rig.rec.report()["time"] == "guard"
    finally:
        await rig.rec.stop()


async def test_no_guard_when_stm_has_no_schedule(tmp_path):
    rig = Rig(tmp_path, now=dt.datetime(2026, 5, 4, 7, 59, 30))
    await rig.rec.start()
    try:
        await rig.feed(rig.status(feed_times=ZERO, time=T(0, 0, 5)))
        # the schedule only starts with TIME_SYNC, so 08:00 will still fire
        assert rig.sender.types() == [SetFeedTimes, TimeSync]
    finally:
        await rig.rec.stop()


async def test_warns_about_skipped_feeding(tmp_path, caplog):
    rig = Rig(tmp_path, now=dt.datetime(2026, 5, 4, 13, 10, 0))
    await rig.rec.start()
    try:
        await rig.sync_once()
        with caplog.at_level(logging.WARNING, logger="feeder"):
            await rig.feed(rig.status(time=T(12, 50, 0)))  # STM 20 min late
        assert rig.sender.types() == [TimeSync]
        assert "13:00" in caplog.text and "skipped" in caplog.text
    finally:
        await rig.rec.stop()


async def test_timeout_backs_off(rig):
    await rig.sync_once()
    rig.sender.outcomes = [(Outcome.TIMEOUT, None)]
    await rig.feed(rig.status(revolution=1.0, feed_times=ZERO))
    assert rig.sender.types() == [SetFeedTimes]  # stopped after the failure
    rig.clock.advance(1)
    await rig.feed(rig.status(revolution=1.0, feed_times=ZERO))
    assert rig.sender.types() == [SetFeedTimes]  # still backing off
    rig.clock.advance(5)
    await rig.feed(rig.status(revolution=1.0, feed_times=ZERO))
    assert rig.sender.types() == [SetFeedTimes, SetFeedTimes, SetRevolution]


async def test_rejected_value_is_not_resent_until_config_changes(rig):
    await rig.sync_once()
    rig.sender.outcomes = [(Outcome.NACK, 2)]
    await rig.feed(rig.status(revolution=1.0))
    rig.clock.advance(10)
    await rig.feed(rig.status(revolution=1.0))
    assert rig.sender.types() == [SetRevolution]
    assert rig.rec.report()["revolution"] == "rejected"
    rig.store.update(rig.store.current.replace(revolution=2.0))
    await asyncio.sleep(0)
    await rig.rec._task
    assert rig.sender.types() == [SetRevolution, SetRevolution]
    assert rig.sender.sent[-1].revolutions == 2.0


async def test_config_change_applies_without_waiting_for_status(rig):
    await rig.sync_once()
    await rig.feed(rig.status())
    rig.store.update(rig.store.current.replace(feed_times=(T(7, 0), T(12, 0), T(17, 0))))
    await asyncio.sleep(0)
    await rig.rec._task
    assert rig.sender.types() == [SetFeedTimes]


async def test_manual_time_sync_counts_as_sync(rig):
    await rig.sync_once()
    rig.clock.advance(3590)
    result = await rig.sender.send(TimeSync(T(12, 0)))  # e.g. from the console
    assert result.ok
    rig.clock.advance(20)
    await rig.feed(rig.status())
    assert rig.sender.types() == [TimeSync]  # only the manual one


async def test_restores_configuration_after_simulated_stm_reset(tmp_path):
    bus = EventBus()
    sim = StmSimulator(status_interval=0.05)
    link = StmLink(SimTransport(sim), bus, reply_timeout=0.05, heartbeat_interval=0.05)
    store = ConfigStore(tmp_path / "config.json", bus, default=CONFIG)
    rec = Reconciler(link, store, SystemClock(require_sync=False), bus, grace=0.2)
    await link.start()
    await rec.start()

    async def wait_in_sync():
        for _ in range(60):
            if rec.in_sync:
                return
            await asyncio.sleep(0.05)
        raise AssertionError(f"not in sync: {rec.report()}")

    try:
        await wait_in_sync()
        assert sim.feed_times == CONFIG.feed_times
        assert sim.revolution == pytest.approx(1.5)
        assert sim.time_synced
        sim.reset()
        await asyncio.sleep(0.1)
        await wait_in_sync()
        assert sim.feed_times == CONFIG.feed_times
        assert sim.revolution == pytest.approx(1.5)
        assert sim.time_synced
    finally:
        await rec.stop()
        await link.stop()


async def test_report_is_updated_as_soon_as_config_changes(rig):
    await rig.sync_once()
    await rig.feed(rig.status())
    assert rig.rec.report()["in_sync"]
    rig.store.update(rig.store.current.replace(revolution=3.0))
    # no await: the reconcile task has not run yet
    assert rig.rec.report()["revolution"] == "mismatch"
    await asyncio.sleep(0)
    await rig.rec._task
    assert rig.rec.report()["revolution"] == "pending"


async def test_new_value_is_sent_during_grace_of_the_previous_one(rig):
    await rig.sync_once()
    await rig.feed(rig.status(revolution=1.0))
    assert rig.sender.types() == [SetRevolution]  # 1.5 sent and ACKed, grace running
    rig.store.update(rig.store.current.replace(revolution=2.0))
    await asyncio.sleep(0)
    await rig.rec._task
    assert [c.revolutions for c in rig.sender.sent] == [1.5, 2.0]


async def test_apply_feed_times_is_sent_once_with_reconciler_running(tmp_path):
    from feeder.protocol.messages import LogicState as LS
    from tests.support import ConsoleRig

    rig = ConsoleRig(tmp_path)
    await rig.reconciler.start()
    try:
        rig.link.set_status(LS.WAITING)
        status = rig.link.last_status
        rig.bus.publish(Topic.STATUS, status)  # in sync except the initial TIME_SYNC
        await asyncio.sleep(0)
        await rig.reconciler._task
        rig.link.sent.clear()

        applied = await rig.service.apply_feed_times((T(7, 0), T(12, 0), T(17, 0)))
        assert applied.result.ok
        await asyncio.sleep(0)
        if rig.reconciler._task is not None:
            await rig.reconciler._task
        rig.bus.publish(Topic.STATUS, status)  # STM has not applied it yet: still old times
        await asyncio.sleep(0)
        await rig.reconciler._task
        sent = [type(c).__name__ for c in rig.link.sent]
        assert sent == ["SetFeedTimes"]
        assert rig.reconciler.report()["feed_times"] == "pending"
    finally:
        await rig.reconciler.stop()
