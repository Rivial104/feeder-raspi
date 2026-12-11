"""Tests for the status, link and log console commands."""

from __future__ import annotations

import datetime as dt

import pytest

from feeder.console.base import Level
from feeder.console.commands.link import LinkCommand
from feeder.console.commands.log import LogCommand
from feeder.console.commands.status import StatusCommand, format_wait
from feeder.console.console import Console
from feeder.protocol.messages import LogicState


@pytest.fixture
def con(rig):
    return Console(rig.service, commands=[StatusCommand(), LinkCommand(), LogCommand()])


def levels(out, text):
    return [line.level for line in out.lines if text in line.text]


async def test_status_before_any_status(rig, con):
    out = await con.execute("status", "t")
    assert Level.WARN in levels(out, "no STATUS received from the STM yet")
    assert any(line.text.startswith("link") for line in out.lines)


async def test_status_after_status(rig, con):
    rig.link.set_status()
    out = await con.execute("st", "t")
    assert "WAITING" in out.text
    assert "08:00 13:00 18:00" in out.text
    assert "1.50 rev" in out.text
    assert "142 87 120 133 mm" in out.text
    assert "stm clock  14:23:05" in out.text
    assert "connected (last status 0.4 s ago)" in out.text
    assert levels(out, "link") == [Level.OK]
    assert all(line.level is not Level.ERROR for line in out.lines)


async def test_status_no_hb_warns(rig, con):
    rig.link.set_status(LogicState.NO_HB)
    out = await con.execute("status", "t")
    assert levels(out, "NO_HB") == [Level.WARN]


async def test_status_ntp_unsynced(rig, con):
    rig.link.set_status()
    rig.clock.synchronized = False
    out = await con.execute("status", "t")
    assert Level.WARN in levels(out, "ntp")


async def test_status_feed_time_mismatch_shows_desired(rig, con):
    rig.link.set_status()
    rig.store.update(
        rig.store.current.replace(feed_times=(dt.time(9, 0), dt.time(13, 0), dt.time(18, 0)))
    )
    out = await con.execute("status", "t")
    assert "desired" in out.text
    assert "09:00 13:00 18:00" in out.text


async def test_status_next_feeding(rig, con):
    rig.link.set_status()
    out = await con.execute("status", "t")
    assert "next 18:00 in 3h 36m" in out.text


def test_format_wait():
    assert format_wait(30) == "<1m"
    assert format_wait(300) == "5m"
    assert format_wait(3 * 3600 + 37 * 60) == "3h 37m"


@pytest.mark.parametrize("cmd", ["status x", "link x"])
async def test_extra_args_usage(con, cmd):
    out = await con.execute(cmd, "t")
    assert any(line.text.startswith("usage:") for line in out.lines)


async def test_link_counters_and_warnings(rig, con):
    rig.link.set_status()
    out = await con.execute("link", "t")
    assert "tx frames" in out.text and "120" in out.text
    assert "discarded bytes" in out.text
    assert levels(out, "CRC errors") == [Level.WARN]
    assert levels(out, "STATUS lost") == [Level.WARN]
    assert levels(out, "STM resets") == [Level.WARN]
    assert levels(out, "timeouts") == [Level.INFO, Level.INFO]  # frame timeouts, timeouts (0)
    assert levels(out, "tx errors") == [Level.INFO]


async def test_log_default_and_order(rig, con):
    rig.events.info("a", "first")
    rig.events.warn("b", "second")
    out = await con.execute("log", "t")
    assert [line.level for line in out.lines] == [Level.INFO, Level.WARN]
    assert "info  a: first" in out.lines[0].text
    assert "warn  b: second" in out.lines[1].text


async def test_log_limit(rig, con):
    for i in range(5):
        rig.events.info("s", f"m{i}")
    out = await con.execute("log 2", "t")
    assert [line.text[-2:] for line in out.lines] == ["m3", "m4"]


async def test_log_level_filter(rig, con):
    rig.events.info("s", "fine")
    rig.events.error("s", "broken")
    out = await con.execute("log --level error", "t")
    assert len(out.lines) == 1
    assert out.lines[0].level is Level.ERROR


async def test_log_actor_suffix(rig, con):
    rig.events.info("s", "with", actor="anna")
    rig.events.info("s", "without")
    out = await con.execute("log", "t")
    assert out.lines[0].text.endswith("with (by anna)")
    assert "(by" not in out.lines[1].text


async def test_log_empty(con):
    out = await con.execute("log", "t")
    assert out.text == "no events"


@pytest.mark.parametrize("cmd", ["log 0", "log abc", "log --level loud", "log --bogus", "log 1 2"])
async def test_log_bad_args(con, cmd):
    out = await con.execute(cmd, "t")
    assert any(line.text.startswith("usage:") for line in out.lines)
