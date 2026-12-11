import asyncio
import datetime as dt

import pytest

from feeder.core.events import EventBus, Topic
from feeder.link.sim_transport import SimTransport
from feeder.link.stm_link import LinkState, Outcome, StmLink
from feeder.link.transport import TransportError
from feeder.protocol.frame import Frame, MsgType
from feeder.protocol.messages import (
    CommandValidationError,
    Heartbeat,
    LogicState,
    SetRevolution,
    Spin,
    StatusMessage,
    Stop,
)
from feeder.protocol.parser import FrameParser

FAST = {"reply_timeout": 0.05, "heartbeat_interval": 10.0, "watchdog_interval": 0.02}


class ScriptedDevice:
    """Records frames from the host; ``responder(frame)`` returns frames to send back."""

    def __init__(self, responder=None):
        self.responder = responder or ack_all
        self.received: list[Frame] = []
        self.raw: list[bytes] = []
        self._parser = FrameParser()
        self._to_host = None

    def connect(self, to_host):
        self._to_host = to_host

    def receive(self, data):
        self.raw.append(data)
        loop = asyncio.get_running_loop()
        for frame in self._parser.feed(data, loop.time()):
            self.received.append(frame)
            for reply in self.responder(frame) or []:
                loop.call_soon(self._to_host, reply.encode())

    def send(self, frame: Frame):
        self._to_host(frame.encode())

    async def start(self):
        pass

    async def stop(self):
        pass

    def commands(self):
        return [f for f in self.received if f.type != MsgType.HEARTBEAT]


def ack_all(frame):
    if frame.type == MsgType.HEARTBEAT:
        return []
    return [Frame(MsgType.ACK, frame.seq)]


def status(seq, state=LogicState.WAITING):
    t = dt.time(0, 0, 0)
    return StatusMessage(seq, state, dt.time(12, 0, 0), (t, t, t), 1.0, (100, 100, 100, 100))


@pytest.fixture
async def make_link():
    links = []

    async def factory(device, **kwargs):
        bus = EventBus()
        link = StmLink(SimTransport(device), bus, **{**FAST, **kwargs})
        await link.start()
        links.append(link)
        return link, bus

    yield factory
    for link in links:
        await link.stop()


async def test_ack_first_try(make_link):
    device = ScriptedDevice()
    link, _ = await make_link(device, initial_seq=10)
    result = await link.send(Spin())
    assert result.outcome is Outcome.ACK
    assert result.ok
    assert result.attempts == 1
    assert result.seq == 11
    assert device.commands()[0] == Frame(MsgType.CMD_SPIN, 11)


async def test_lost_reply_resends_identical_frame(make_link):
    calls = []

    def drop_first(frame):
        if frame.type == MsgType.HEARTBEAT:
            return []
        calls.append(frame)
        return [] if len(calls) == 1 else [Frame(MsgType.ACK, frame.seq)]

    device = ScriptedDevice(drop_first)
    link, _ = await make_link(device)
    result = await link.send(SetRevolution(1.5))
    assert result.outcome is Outcome.ACK
    assert result.attempts == 2
    assert calls[0] == calls[1]  # same SEQ and payload
    assert link.stats.retries == 1


async def test_timeout_after_three_sends(make_link):
    device = ScriptedDevice(lambda frame: [])
    link, _ = await make_link(device)
    result = await link.send(Spin())
    assert result.outcome is Outcome.TIMEOUT
    assert result.attempts == 3
    cmds = device.commands()
    assert len(cmds) == 3
    assert len(set(cmds)) == 1
    assert link.stats.timeouts == 1


async def test_nack_is_not_retried(make_link):
    device = ScriptedDevice(
        lambda f: [] if f.type == MsgType.HEARTBEAT else [Frame(MsgType.NACK, f.seq, b"\x03")]
    )
    link, _ = await make_link(device)
    result = await link.send(Spin())
    assert result.outcome is Outcome.NACK
    assert result.nack_code == 3
    assert len(device.commands()) == 1
    assert "BUSY" in result.describe()


async def test_seq_increments_and_wraps(make_link):
    device = ScriptedDevice()
    link, _ = await make_link(device, initial_seq=254)
    seqs = [(await link.send(Stop())).seq for _ in range(3)]
    assert seqs == [255, 0, 1]


async def test_reply_with_wrong_seq_is_ignored(make_link):
    def wrong_then_right(frame):
        if frame.type == MsgType.HEARTBEAT:
            return []
        return [Frame(MsgType.ACK, (frame.seq - 1) & 0xFF), Frame(MsgType.ACK, frame.seq)]

    device = ScriptedDevice(wrong_then_right)
    link, _ = await make_link(device)
    result = await link.send(Stop())
    assert result.ok
    assert link.stats.unexpected_frames == 1


async def test_commands_are_serialized(make_link):
    device = ScriptedDevice()
    link, _ = await make_link(device, initial_seq=0)
    results = await asyncio.gather(*(link.send(Stop()) for _ in range(5)))
    assert sorted(r.seq for r in results) == [1, 2, 3, 4, 5]
    assert all(r.attempts == 1 for r in results)


async def test_status_published_during_command(make_link):
    def ack_with_status_first(frame):
        if frame.type == MsgType.HEARTBEAT:
            return []
        return [status(7).to_frame(), Frame(MsgType.ACK, frame.seq)]

    device = ScriptedDevice(ack_with_status_first)
    link, bus = await make_link(device)
    seen = []
    bus.on(Topic.STATUS, lambda ev: seen.append(ev.payload))
    result = await link.send(Spin())
    assert result.ok
    assert [s.seq for s in seen] == [7]
    assert link.last_status.seq == 7


async def test_status_gaps_and_reset(make_link):
    device = ScriptedDevice()
    link, _ = await make_link(device)
    for seq in (5, 6, 9, 0, 1):
        device.send(status(seq).to_frame())
    assert link.stats.status_rx == 5
    assert link.stats.status_lost == 2  # 7 and 8
    assert link.stats.stm_resets_suspected == 1


async def test_command_result_published(make_link):
    device = ScriptedDevice()
    link, bus = await make_link(device)
    results = []
    bus.on(Topic.COMMAND, lambda ev: results.append(ev.payload))
    await link.send(Spin())
    assert len(results) == 1 and results[0].ok


async def test_heartbeat_sent_periodically(make_link):
    device = ScriptedDevice()
    await make_link(device, heartbeat_interval=0.02)
    await asyncio.sleep(0.11)
    beats = [f for f in device.received if f.type == MsgType.HEARTBEAT]
    assert len(beats) >= 4
    assert all(f.seq == 0 and f.payload == b"" for f in beats)


async def test_link_state_transitions(make_link):
    device = ScriptedDevice()
    link, bus = await make_link(device, stale_after=0.05, disconnected_after=0.12)
    states = []
    bus.on(Topic.LINK, lambda ev: states.append(ev.payload["state"]))
    assert link.state is LinkState.DISCONNECTED
    device.send(status(1).to_frame())
    assert link.state is LinkState.CONNECTED
    await asyncio.sleep(0.25)
    assert link.state is LinkState.DISCONNECTED
    assert states == ["connected", "stale", "disconnected"]


async def test_invalid_command_raises_without_sending(make_link):
    device = ScriptedDevice()
    link, _ = await make_link(device)
    with pytest.raises(CommandValidationError):
        await link.send(SetRevolution(0.0))
    with pytest.raises(ValueError):
        await link.send(Heartbeat())
    assert device.commands() == []


async def test_write_errors_count_as_silent_attempts(make_link):
    device = ScriptedDevice()
    link, _ = await make_link(device)

    async def broken_write(data):
        raise TransportError("unplugged")

    link._transport.write = broken_write
    result = await link.send(Spin())
    assert result.outcome is Outcome.TIMEOUT
    assert link.stats.tx_errors >= 3  # 3 command sends (+ heartbeat)


async def test_snapshot_contains_stats(make_link):
    device = ScriptedDevice()
    link, _ = await make_link(device)
    await link.send(Spin())
    snap = link.snapshot()
    assert snap["acks"] == 1
    assert snap["state"] == "disconnected"
    assert "crc_errors" in snap
