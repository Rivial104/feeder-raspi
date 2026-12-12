import datetime as dt

import pytest

from feeder.core.eventlog import EventLog
from feeder.core.events import EventBus, Topic
from feeder.domain.clock import FakeClock
from feeder.domain.config_store import ConfigError, ConfigStore
from feeder.domain.reconciler import Reconciler
from feeder.domain.service import (
    ClockNotSynchronizedError,
    FeederService,
    GuardWindowError,
)
from feeder.domain.state import FeederState
from feeder.link.stm_link import CommandResult, Outcome
from feeder.protocol.messages import Spin, SpinDirection, Stop, TimeSync, Unjam

T = dt.time


class FakeLink:
    def __init__(self, bus, outcome=Outcome.ACK, nack_code=None):
        self.bus = bus
        self.outcome = outcome
        self.nack_code = nack_code
        self.last_status = None
        self.sent = []

    async def send(self, command):
        self.sent.append(command)
        result = CommandResult(command, self.outcome, 1, 1, 0.01, self.nack_code)
        self.bus.publish(Topic.COMMAND, result)
        return result

    def snapshot(self):
        return {"state": "connected"}


class Env:
    def __init__(self, tmp_path):
        self.path = tmp_path / "config.json"
        self.bus = EventBus()
        self.log = EventLog(self.bus)
        self.clock = FakeClock()
        self.link = FakeLink(self.bus)
        self.store = ConfigStore(self.path, self.bus)
        self.reconciler = Reconciler(self.link, self.store, self.clock, self.bus)
        self.state = FeederState(
            self.bus, self.link, self.store, self.reconciler, self.clock, self.log
        )
        self.service = FeederService(
            self.link, self.store, self.reconciler, self.state, self.clock, self.log
        )
        self.config_events = []
        self.bus.on(Topic.CONFIG, self.config_events.append)

    def entries(self, level=None):
        return [e for e in self.log.recent() if level is None or e.level == level]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


# ---- spin / stop ----------------------------------------------------------------------------


async def test_spin_ack_logs_info_with_actor(env):
    result = await env.service.spin("alice")
    assert result.ok
    assert isinstance(env.link.sent[0], Spin)
    (entry,) = env.entries()
    assert entry.level == "info"
    assert entry.actor == "alice"
    assert entry.message.startswith("manual feeding: SPIN: ACK")


async def test_reverse_spin_logs_info_with_actor(env):
    result = await env.service.spin("alice", direction=SpinDirection.REVERSE)
    assert result.ok
    assert env.link.sent == [Spin(SpinDirection.REVERSE)]
    (entry,) = env.entries()
    assert entry.actor == "alice"
    assert entry.message.startswith("reverse spin: SPIN reverse: ACK")


async def test_unjam_logs_info_with_actor(env):
    result = await env.service.unjam(90, "carol")
    assert result.ok
    assert env.link.sent == [Unjam(90)]
    (entry,) = env.entries()
    assert entry.actor == "carol"
    assert entry.message.startswith("unjam: UNJAM 90 s: ACK")


async def test_spin_timeout_warns_and_does_not_resend(env):
    env.link.outcome = Outcome.TIMEOUT
    result = await env.service.spin("bob")
    assert result.outcome is Outcome.TIMEOUT
    assert len(env.link.sent) == 1
    (entry,) = env.entries()
    assert entry.level == "warn"
    assert entry.actor == "bob"
    assert "check the status" in entry.message


async def test_spin_nack_logs_info_with_code(env):
    env.link.outcome = Outcome.NACK
    env.link.nack_code = 3
    result = await env.service.spin()
    assert not result.ok
    (entry,) = env.entries()
    assert entry.level == "info"
    assert "NACK" in entry.message
    assert "BUSY" in entry.message
    assert entry.actor is None


async def test_stop(env):
    result = await env.service.stop("carol")
    assert result.ok
    assert isinstance(env.link.sent[0], Stop)
    (entry,) = env.entries()
    assert entry.level == "info"
    assert entry.actor == "carol"
    assert entry.message.startswith("stop: STOP: ACK")


# ---- sync_time ------------------------------------------------------------------------------


async def test_sync_time_refused_when_clock_unsynchronized(env):
    env.clock.synchronized = False
    with pytest.raises(ClockNotSynchronizedError):
        await env.service.sync_time()
    assert env.link.sent == []


async def test_sync_time_force_with_unsynchronized_clock(env):
    env.clock.synchronized = False
    result = await env.service.sync_time("dave", force=True)
    assert result.ok
    assert env.link.sent == [TimeSync(T(12, 0, 0))]
    (entry,) = env.entries()
    assert entry.actor == "dave"
    assert entry.message.startswith("time sync:")


async def test_sync_time_sends_current_time(env):
    await env.service.sync_time()
    assert env.link.sent == [TimeSync(T(12, 0, 0))]


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (dt.datetime(2025, 1, 1, 12, 0, 0, 600_000), T(12, 0, 1)),
        (dt.datetime(2025, 1, 1, 12, 0, 0, 400_000), T(12, 0, 0)),
        (dt.datetime(2025, 1, 1, 12, 0, 0, 500_000), T(12, 0, 1)),
        (dt.datetime(2025, 1, 1, 12, 0, 59, 600_000), T(12, 1, 0)),
        (dt.datetime(2025, 1, 1, 23, 59, 59, 700_000), T(0, 0, 0)),
    ],
)
async def test_sync_time_rounds_to_whole_seconds(env, now, expected):
    env.clock.set(now)
    await env.service.sync_time()
    (sent,) = env.link.sent
    assert sent.time == expected
    assert sent.time.microsecond == 0


@pytest.mark.parametrize(
    "now",
    [
        dt.datetime(2025, 1, 1, 7, 59, 30),
        dt.datetime(2025, 1, 1, 8, 0, 0),
        dt.datetime(2025, 1, 1, 8, 1, 0),  # exactly at the window edge
    ],
)
async def test_sync_time_refused_in_guard_window(env, now):
    env.clock.set(now)
    with pytest.raises(GuardWindowError):
        await env.service.sync_time()
    assert env.link.sent == []


async def test_sync_time_guard_window_wraps_midnight(env):
    env.service.set_feed_times([T(0, 0), T(13, 0), T(18, 0)])
    env.clock.set(dt.datetime(2025, 1, 1, 23, 59, 30))
    with pytest.raises(GuardWindowError):
        await env.service.sync_time()


async def test_sync_time_just_outside_guard_window(env):
    env.clock.set(dt.datetime(2025, 1, 1, 8, 1, 1))
    await env.service.sync_time()
    assert len(env.link.sent) == 1


async def test_sync_time_force_ignores_guard_window(env):
    env.clock.set(dt.datetime(2025, 1, 1, 8, 0, 0))
    result = await env.service.sync_time(force=True)
    assert result.ok
    assert env.link.sent == [TimeSync(T(8, 0, 0))]


# ---- set_feed_times -------------------------------------------------------------------------


async def test_set_feed_times_persists_and_publishes(env):
    change = env.service.set_feed_times([T(7, 30), T(14, 0), T(20, 15)], "erin")
    assert change.config.feed_times == (T(7, 30), T(14, 0), T(20, 15))
    assert change.warnings == []
    assert env.service.config == change.config

    reloaded = ConfigStore(env.path)
    assert reloaded.load().feed_times == (T(7, 30), T(14, 0), T(20, 15))

    (event,) = env.config_events
    assert event.payload == change.config
    (entry,) = env.entries()
    assert entry.level == "info"
    assert entry.actor == "erin"
    assert entry.message == "feed times set to 07:30 14:00 20:15"


@pytest.mark.parametrize("feed", [T(12, 0), T(12, 1), T(12, 2), T(11, 59)])
async def test_set_feed_times_close_to_now_does_not_warn(env, feed):
    # The user decides; no "too soon" warning (removed on request).
    change = env.service.set_feed_times([feed, T(14, 0), T(20, 0)], "x")
    assert change.warnings == []
    assert [e.level for e in env.entries()] == ["info"]


async def test_set_feed_times_warns_on_shared_time(env):
    change = env.service.set_feed_times([T(9, 0), T(9, 0), T(20, 0)])
    assert len(change.warnings) == 1
    assert "share a time" in change.warnings[0]


async def test_set_feed_times_duplicate_soon_time_warns_once(env):
    change = env.service.set_feed_times([T(12, 1), T(12, 1), T(20, 0)])
    assert len(change.warnings) == 1
    assert "share a time" in change.warnings[0]


@pytest.mark.parametrize(
    "times",
    [
        [T(8, 0), T(13, 0)],
        [T(8, 0)] * 4,
        [T(8, 0, 30), T(13, 0), T(18, 0)],
        ["08:00", T(13, 0), T(18, 0)],
    ],
)
async def test_set_feed_times_invalid_leaves_config_unchanged(env, times):
    before = env.service.config
    with pytest.raises(ConfigError):
        env.service.set_feed_times(times)
    assert env.service.config == before
    assert not env.path.exists()
    assert env.config_events == []
    assert env.entries() == []


# ---- set_revolution -------------------------------------------------------------------------


async def test_set_revolution_persists(env):
    change = env.service.set_revolution(3, "fay")
    assert change.config.revolution == 3
    assert change.warnings == []
    assert ConfigStore(env.path).load().revolution == 3
    (event,) = env.config_events
    assert event.payload.revolution == 3
    (entry,) = env.entries()
    assert entry.actor == "fay"
    assert entry.message == "sequences per portion set to 3"


async def test_set_revolution_keeps_feed_times(env):
    before = env.service.config.feed_times
    assert env.service.set_revolution(10).config.feed_times == before


@pytest.mark.parametrize("value", [0, 11, -1, float("nan")])
async def test_set_revolution_rejects_invalid(env, value):
    before = env.service.config
    with pytest.raises(ConfigError):
        env.service.set_revolution(value)
    assert env.service.config == before
    assert not env.path.exists()


# ---- reading --------------------------------------------------------------------------------


async def test_state_returns_snapshot(env):
    snap = env.service.state()
    assert snap == env.state.snapshot()
    assert snap["stm"] is None


async def test_recent_events_filters_by_level(env):
    env.log.info("t", "a")
    env.log.warn("t", "b")
    assert [e.message for e in env.service.recent_events(min_level="warn")] == ["b"]
    assert len(env.service.recent_events()) == 2
