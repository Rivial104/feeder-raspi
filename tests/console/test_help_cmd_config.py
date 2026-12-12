"""Tests for the help, cmd, config and clear console commands."""

import datetime as dt

import pytest

from feeder.console.base import Level
from feeder.console.commands.clear import ClearCommand
from feeder.console.commands.cmd import CmdCommand
from feeder.console.commands.config import ConfigCommand
from feeder.console.commands.help import HelpCommand
from feeder.console.console import Console
from feeder.link.stm_link import Outcome
from feeder.protocol.messages import NackCode, Spin, SpinDirection, Stop, TimeSync


@pytest.fixture(autouse=True)
def _console(rig):
    rig.console = Console(
        rig.service, commands=[HelpCommand(), CmdCommand(), ConfigCommand(), ClearCommand()]
    )


def levels(out):
    return [line.level for line in out.lines]


async def test_help_lists_every_command(rig):
    out = await rig.run("help")
    for name in ("help", "cmd", "config", "clear"):
        assert any(line.text.startswith(name) for line in out.lines)
    assert "help <command>" in out.lines[-1].text


@pytest.mark.parametrize("word", ["cmd", "CMD"])
async def test_help_for_one_command(rig, word):
    out = await rig.run(f"help {word}")
    assert "usage: cmd spin" in out.text
    assert "--force" in out.text
    assert "`config`" in out.text


async def test_help_for_alias(rig):
    out = await rig.run("help cls")
    assert "usage: clear" in out.text
    assert "aliases: cls" in out.text
    assert "usage: help" in (await rig.run("? help")).text


async def test_help_unknown(rig):
    out = await rig.run("help nope")
    assert out.lines[0].level is Level.ERROR
    assert "unknown command: nope" in out.lines[0].text
    assert "usage: help" in out.text


async def test_cmd_spin_ack(rig):
    out = await rig.run("cmd spin")
    assert levels(out) == [Level.OK]
    assert "ACK" in out.text
    assert [type(c) for c in rig.link.sent] == [Spin]


async def test_cmd_spin_timeout_warns_once(rig):
    rig.link.outcome = Outcome.TIMEOUT
    out = await rig.run("cmd spin")
    assert set(levels(out)) == {Level.WARN}
    assert "`status`" in out.text
    assert len(rig.link.sent) == 1


async def test_cmd_spin_nack_queue_full(rig):
    rig.link.outcome = Outcome.NACK
    rig.link.nack_code = NackCode.BUSY
    out = await rig.run("cmd spin")
    assert set(levels(out)) == {Level.ERROR}
    assert "queue is full" in out.text


@pytest.mark.parametrize(
    ("arg", "direction"), [("-1", SpinDirection.REVERSE), ("1", SpinDirection.FORWARD)]
)
async def test_cmd_spin_direction(rig, arg, direction):
    out = await rig.run(f"cmd spin {arg}")
    assert levels(out) == [Level.OK]
    assert rig.link.sent == [Spin(direction)]


@pytest.mark.parametrize("line", ["cmd spin 0", "cmd spin -2", "cmd spin x", "cmd spin -1 -1"])
async def test_cmd_spin_bad_direction(rig, line):
    out = await rig.run(line)
    assert out.lines[0].level is Level.ERROR
    assert "1 or -1 (backwards)" in out.text
    assert rig.link.sent == []


async def test_cmd_stop(rig):
    out = await rig.run("cmd stop")
    assert levels(out) == [Level.OK]
    assert [type(c) for c in rig.link.sent] == [Stop]


async def test_cmd_sync_outside_guard_window(rig):
    out = await rig.run("cmd sync")
    assert levels(out) == [Level.OK]
    assert [type(c) for c in rig.link.sent] == [TimeSync]


async def test_cmd_sync_near_feed_time_refused_then_forced(rig):
    rig.clock.set(dt.datetime(2026, 5, 4, 13, 0, 1))
    out = await rig.run("cmd sync")
    assert levels(out) == [Level.ERROR]
    assert "13:00" in out.text
    assert rig.link.sent == []
    out = await rig.run("cmd sync --force")
    assert levels(out) == [Level.OK]
    assert [type(c) for c in rig.link.sent] == [TimeSync]


@pytest.mark.parametrize(
    "line", ["cmd", "cmd bogus", "cmd spin now", "cmd sync --x", "cmd sync a b"]
)
async def test_cmd_usage(rig, line):
    out = await rig.run(line)
    assert out.lines[-1].level is Level.INFO
    assert out.lines[-1].text.startswith("usage: cmd")
    assert rig.link.sent == []


async def test_config_shows_times_and_sync_state(rig):
    out = await rig.run("config")
    assert "08:00 13:00 18:00" in out.text
    assert "1.5" in out.text
    assert "[" in out.text and "]" in out.text
    assert len(out.lines) >= 3


async def test_config_times_sets_and_persists(rig):
    out = await rig.run("config times 7:30 12:00 19:15")
    assert out.lines[0].level is Level.OK
    assert "07:30 12:00 19:15" in out.lines[0].text
    assert "SET_FEED_TIMES 07:30:00 12:00:00 19:15:00: ACK" in out.text
    assert [f"{t:%H:%M}" for t in rig.store.current.feed_times] == ["07:30", "12:00", "19:15"]
    assert type(rig.link.sent[-1]).__name__ == "SetFeedTimes"


async def test_config_times_without_answer_is_saved(rig):
    rig.link.outcome = Outcome.TIMEOUT
    out = await rig.run("config times 7:30 12:00 19:15")
    assert "did not answer" in out.text
    assert "reconciler will send it again" in out.lines[-1].text
    assert rig.store.current.feed_times[0] == dt.time(7, 30)


async def test_config_times_rejected_is_not_saved(rig):
    rig.link.outcome = Outcome.NACK
    rig.link.nack_code = 2
    out = await rig.run("config times 7:30 12:00 19:15")
    assert out.lines[-1].level is Level.ERROR
    assert "NOT saved" in out.lines[-1].text
    assert rig.store.current.feed_times[0] == dt.time(8, 0)


async def test_config_push_sends_saved_config(rig):
    out = await rig.run("config push")
    assert [type(c).__name__ for c in rig.link.sent] == ["SetFeedTimes", "SetRevolution"]
    assert rig.link.sent[0].times == rig.store.current.feed_times
    assert levels(out) == [Level.OK, Level.OK]
    usage = await rig.run("config push now")
    assert usage.lines[-1].text.startswith("usage: config")


async def test_config_times_warns_on_duplicates(rig):
    out = await rig.run("config times 08:00 08:00 18:00")
    assert Level.WARN in levels(out)
    assert "share a time" in out.text


async def test_config_times_wrong_count(rig):
    out = await rig.run("config times 08:00 12:00")
    assert out.lines[-1].text.startswith("usage: config")


async def test_config_times_invalid(rig):
    out = await rig.run("config times 25:00 12:00 18:00")
    assert levels(out) == [Level.ERROR]
    assert rig.store.current.feed_times[0] == dt.time(8, 0)


async def test_config_rev(rig):
    out = await rig.run("config rev 2.5")
    assert out.lines[0].level is Level.OK
    assert rig.store.current.revolution == 2.5
    assert (await rig.run("config revolution 3")).lines[0].level is Level.OK
    assert rig.store.current.revolution == 3


async def test_config_rev_not_a_number(rig):
    out = await rig.run("config rev abc")
    assert "not a number" in out.text
    assert out.lines[-1].text.startswith("usage: config")


async def test_config_rev_out_of_range(rig):
    out = await rig.run("config rev 0")
    assert levels(out) == [Level.ERROR]
    assert rig.store.current.revolution == 1.5


async def test_config_bogus_subcommand(rig):
    out = await rig.run("config what")
    assert out.lines[-1].text.startswith("usage: config")


async def test_clear(rig):
    out = await rig.run("clear")
    assert out.clear is True
    assert out.lines == []
    assert (await rig.run("cls")).clear is True


async def test_actor_recorded(rig):
    await rig.run("cmd spin", actor="alice")
    await rig.run("config rev 2", actor="bob")
    actors = {e.actor for e in rig.events.recent()}
    assert {"alice", "bob"} <= actors
