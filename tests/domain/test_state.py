import datetime as dt

import pytest

from feeder.core.eventlog import EventLog
from feeder.core.events import EventBus, Topic
from feeder.domain.clock import FakeClock
from feeder.domain.config_store import ConfigStore
from feeder.domain.reconciler import Reconciler
from feeder.domain.state import FeederState, next_feeding, status_to_dict
from feeder.link.stm_link import CommandResult, Outcome
from feeder.protocol.messages import (
    LogicState,
    SetRevolution,
    Spin,
    SpinDirection,
    StatusMessage,
)

T = dt.time
FEED = (T(8, 0), T(13, 0), T(18, 0))


def make_status(state=LogicState.WAITING, seq=0):
    return StatusMessage(
        seq=seq,
        logic_state=state,
        time=T(12, 0, 5),
        feed_times=FEED,
        revolution=1.23456,
        sensors_mm=(10, 20, 30, 40),
    )


class FakeLink:
    def __init__(self):
        self.last_status = None

    def snapshot(self):
        return {"state": "connected"}


class Env:
    def __init__(self, tmp_path):
        self.bus = EventBus()
        self.log = EventLog(self.bus)
        self.clock = FakeClock()
        self.link = FakeLink()
        self.store = ConfigStore(tmp_path / "config.json", self.bus)
        self.reconciler = Reconciler(self.link, self.store, self.clock, self.bus)
        self.state = FeederState(
            self.bus, self.link, self.store, self.reconciler, self.clock, self.log
        )

    def status(self, state):
        self.bus.publish(Topic.STATUS, make_status(state))

    def spin_result(self, outcome=Outcome.ACK, command=None):
        result = CommandResult(command or Spin(), outcome, 1, 1, 0.01)
        self.bus.publish(Topic.COMMAND, result)

    def entries(self):
        return [(e.level, e.message) for e in self.log.recent()]


@pytest.fixture
async def env(tmp_path):
    e = Env(tmp_path)
    await e.state.start()
    return e


# ---- status_to_dict -------------------------------------------------------------------------


def test_status_to_dict():
    assert status_to_dict(make_status(LogicState.EMPTY, seq=7)) == {
        "seq": 7,
        "logic_state": "EMPTY",
        "time": "12:00:05",
        "feed_times": ["08:00", "13:00", "18:00"],
        "revolution": 1.235,
        "sensors_mm": [10, 20, 30, 40],
    }


# ---- next_feeding ---------------------------------------------------------------------------


def at(h, m=0, s=0):
    return dt.datetime(2025, 1, 1, h, m, s)


def test_next_feeding_later_today():
    assert next_feeding(FEED, at(12, 0)) == {"time": "13:00", "in_s": 3600}


def test_next_feeding_before_first():
    assert next_feeding(FEED, at(7, 0)) == {"time": "08:00", "in_s": 3600}


def test_next_feeding_wraps_to_tomorrow():
    assert next_feeding(FEED, at(19, 0)) == {"time": "08:00", "in_s": 13 * 3600}


def test_next_feeding_equal_to_now_is_tomorrow():
    assert next_feeding((T(13, 0),) * 3, at(13, 0)) == {"time": "13:00", "in_s": 86400}
    result = next_feeding(FEED, at(13, 0))
    assert result == {"time": "18:00", "in_s": 5 * 3600}


def test_next_feeding_single_time_equal_to_now():
    assert next_feeding((T(13, 0), T(13, 0), T(13, 0)), at(13, 0))["in_s"] == 86400


def test_next_feeding_duplicates():
    assert next_feeding((T(9, 0), T(9, 0), T(20, 0)), at(8, 59, 30)) == {
        "time": "09:00",
        "in_s": 30,
    }


def test_next_feeding_unordered():
    assert next_feeding((T(18, 0), T(8, 0), T(13, 0)), at(12, 0))["time"] == "13:00"


def test_next_feeding_ignores_microseconds_in_in_s():
    now = dt.datetime(2025, 1, 1, 12, 59, 59, 500_000)
    assert next_feeding(FEED, now)["in_s"] == 0


# ---- transitions ----------------------------------------------------------------------------


async def test_first_status_logs_nothing(env):
    env.status(LogicState.FEEDING)
    assert env.entries() == []


async def test_same_state_logs_nothing(env):
    env.status(LogicState.WAITING)
    env.status(LogicState.WAITING)
    assert env.entries() == []


async def test_manual_feeding_after_acked_spin(env):
    env.status(LogicState.WAITING)
    env.spin_result()
    env.clock.advance(1)
    env.status(LogicState.FEEDING)
    assert env.entries() == [("info", "feeding started (manual)")]


async def test_manual_feeding_after_reverse_spin(env):
    env.status(LogicState.WAITING)
    env.spin_result(command=Spin(SpinDirection.REVERSE))
    env.clock.advance(1)
    env.status(LogicState.FEEDING)
    assert env.entries() == [("info", "feeding started (manual, reverse)")]


async def test_feeding_without_spin_is_schedule(env):
    env.status(LogicState.WAITING)
    env.status(LogicState.FEEDING)
    assert env.entries() == [("info", "feeding started (schedule)")]


async def test_old_spin_ack_is_schedule(env):
    env.status(LogicState.WAITING)
    env.spin_result()
    env.clock.advance(3.5)
    env.status(LogicState.FEEDING)
    assert env.entries() == [("info", "feeding started (schedule)")]


async def test_spin_ack_exactly_at_window_is_manual(env):
    env.status(LogicState.WAITING)
    env.spin_result()
    env.clock.advance(3.0)
    env.status(LogicState.FEEDING)
    assert env.entries() == [("info", "feeding started (manual)")]


@pytest.mark.parametrize("outcome", [Outcome.NACK, Outcome.TIMEOUT])
async def test_unacked_spin_does_not_make_manual(env, outcome):
    env.status(LogicState.WAITING)
    env.spin_result(outcome)
    env.status(LogicState.FEEDING)
    assert env.entries() == [("info", "feeding started (schedule)")]


async def test_other_command_does_not_make_manual(env):
    env.status(LogicState.WAITING)
    env.spin_result(command=SetRevolution(1.0))
    env.status(LogicState.FEEDING)
    assert env.entries() == [("info", "feeding started (schedule)")]


async def test_feeding_finished_reports_duration(env):
    env.status(LogicState.WAITING)
    env.status(LogicState.FEEDING)
    env.clock.advance(12)
    env.status(LogicState.WAITING)
    assert env.entries()[-1] == ("info", "feeding finished after 12 s")


async def test_feeding_finished_without_known_start(env):
    env.status(LogicState.FEEDING)  # first status: no start recorded
    env.status(LogicState.WAITING)
    assert env.entries() == [("info", "feeding finished")]


async def test_no_hb_warns_and_recovery_logs_info(env):
    env.status(LogicState.WAITING)
    env.status(LogicState.NO_HB)
    assert [lvl for lvl, _ in env.entries()] == ["warn"]
    assert "NO_HB" in env.entries()[0][1]
    env.status(LogicState.WAITING)
    assert env.entries()[1] == ("info", "STM hears the Raspberry Pi again")


async def test_empty_warns(env):
    env.status(LogicState.WAITING)
    env.status(LogicState.EMPTY)
    assert env.entries() == [("warn", "STM reports the hopper is empty")]


async def test_stop_unsubscribes(env):
    env.status(LogicState.WAITING)
    await env.state.stop()
    env.status(LogicState.FEEDING)
    env.spin_result()
    assert env.entries() == []


# ---- snapshot -------------------------------------------------------------------------------


async def test_snapshot_before_status(env):
    snap = env.state.snapshot()
    assert set(snap) == {"stm", "link", "config", "sync", "clock", "next_feeding"}
    assert snap["stm"] is None
    assert snap["link"] == {"state": "connected"}
    assert snap["config"] == env.store.current.to_dict()
    assert snap["sync"] == env.reconciler.report()
    assert snap["clock"] == {"raspi": "12:00:00", "ntp_synchronized": True}
    assert snap["next_feeding"] == {"time": "13:00", "in_s": 3600}


async def test_snapshot_with_status_and_unsynced_clock(env):
    status = make_status(LogicState.FEEDING, seq=3)
    env.link.last_status = status
    env.clock.synchronized = False
    snap = env.state.snapshot()
    assert snap["stm"] == status_to_dict(status)
    assert snap["clock"]["ntp_synchronized"] is False


async def test_unjamming_logged_with_duration(env):
    env.status(LogicState.WAITING)
    env.status(LogicState.UNJAMMING)
    env.clock.advance(30)
    env.status(LogicState.WAITING)
    assert env.entries() == [
        ("info", "unjamming started"),
        ("info", "unjamming finished after 30 s"),
    ]


async def test_unjam_interrupting_a_portion_warns(env):
    env.status(LogicState.WAITING)
    env.status(LogicState.FEEDING)
    env.clock.advance(4)
    env.status(LogicState.UNJAMMING)
    assert env.entries()[1:] == [
        ("warn", "feeding interrupted after 4 s: portion not finished"),
        ("info", "unjamming started"),
    ]
