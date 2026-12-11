"""StmLink talking to the StmSimulator through SimTransport."""

from __future__ import annotations

import asyncio

import pytest

from feeder.core.events import EventBus, Topic
from feeder.link.sim_transport import SimTransport
from feeder.link.stm_link import Outcome, StmLink
from feeder.protocol.messages import LogicState, Spin, StatusMessage, Stop
from feeder.sim.stm_simulator import StmSimulator

FAST = {"reply_timeout": 0.05, "heartbeat_interval": 10.0, "watchdog_interval": 0.02}


@pytest.fixture
async def make_pair():
    links = []

    async def factory(sim_kwargs=None, **link_kwargs):
        sim = StmSimulator(**{"status_interval": 0.03, **(sim_kwargs or {})})
        bus = EventBus()
        link = StmLink(SimTransport(sim), bus, **{**FAST, **link_kwargs})
        await link.start()
        links.append(link)
        return sim, link, bus

    yield factory
    for link in links:
        await link.stop()


async def test_basic_ack(make_pair):
    sim, link, _ = await make_pair()
    result = await link.send(Spin())
    assert result.outcome is Outcome.ACK
    assert result.attempts == 1
    assert sim.portions_started == 1


async def test_lost_reply_resend_does_not_double_portion(make_pair):
    sim, link, _ = await make_pair()
    sim.drop_next_replies(1)
    result = await link.send(Spin())
    assert result.outcome is Outcome.ACK
    assert result.attempts == 2
    assert sim.portions_started == 1
    assert sim.queue_length == 1


async def test_ignored_frame_executed_exactly_once(make_pair):
    sim, link, _ = await make_pair()
    sim.ignore_next_frames(1)
    result = await link.send(Spin())
    assert result.ok
    assert result.attempts == 2
    assert sim.portions_started == 1


async def test_queue_full_gives_nack_3(make_pair):
    sim, link, _ = await make_pair()
    for _ in range(3):
        assert (await link.send(Spin())).ok
    result = await link.send(Spin())
    assert result.outcome is Outcome.NACK
    assert result.nack_code == 3
    assert (await link.send(Stop())).ok
    assert sim.queue_length == 0


async def test_reset_is_detected_by_link(make_pair):
    sim, link, _ = await make_pair()
    await asyncio.sleep(0.15)
    assert link.stats.status_rx >= 3
    sim.reset()
    await asyncio.sleep(0.1)
    assert link.stats.stm_resets_suspected == 1


async def test_status_reaches_bus(make_pair):
    _, link, bus = await make_pair()
    seen: list[StatusMessage] = []
    bus.on(Topic.STATUS, lambda ev: seen.append(ev.payload))
    await asyncio.sleep(0.15)
    assert len(seen) >= 3
    assert [s.seq for s in seen] == list(range(seen[0].seq, seen[0].seq + len(seen)))
    assert link.last_status is not None


async def test_no_hb_without_heartbeats(make_pair):
    sim, _, _ = await make_pair({"no_hb_timeout": 0.1})
    await asyncio.sleep(0.2)
    assert sim.logic_state is LogicState.NO_HB


async def test_no_no_hb_with_normal_heartbeat(make_pair):
    sim, link, _ = await make_pair({"no_hb_timeout": 0.1}, heartbeat_interval=0.03)
    await asyncio.sleep(0.25)
    assert sim.logic_state is LogicState.WAITING
    assert link.last_status is not None
    assert link.last_status.logic_state is LogicState.WAITING
