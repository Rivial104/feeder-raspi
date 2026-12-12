"""StmSimulator on its own: driven with encoded frames, replies captured."""

from __future__ import annotations

import asyncio
import datetime as dt
import struct

import pytest

from feeder.protocol.frame import Frame, MsgType
from feeder.protocol.messages import LogicState, SpinDirection, StatusMessage
from feeder.protocol.parser import FrameParser
from feeder.sim.stm_simulator import StmSimulator


class Rig:
    def __init__(self, sim: StmSimulator) -> None:
        self.sim = sim
        self.out: list[Frame] = []
        self.raw: list[bytes] = []
        self._parser = FrameParser()
        sim.connect(self._on_bytes)

    def _on_bytes(self, data: bytes) -> None:
        self.raw.append(data)
        self.out.extend(self._parser.feed(data, asyncio.get_running_loop().time()))

    def send(self, mtype: MsgType | int, seq: int, payload: bytes = b"") -> None:
        self.sim.receive(Frame(int(mtype), seq, payload).encode())

    async def cmd(self, mtype: MsgType | int, seq: int, payload: bytes = b"") -> Frame:
        before = len(self.replies())
        self.send(mtype, seq, payload)
        await asyncio.sleep(0.03)
        replies = self.replies()
        assert len(replies) == before + 1
        return replies[-1]

    def replies(self) -> list[Frame]:
        return [f for f in self.out if f.type in (MsgType.ACK, MsgType.NACK)]

    def statuses(self) -> list[StatusMessage]:
        return [StatusMessage.from_frame(f) for f in self.out if f.type == MsgType.STATUS]


@pytest.fixture
async def make_rig():
    rigs = []

    async def factory(**kwargs) -> Rig:
        kwargs.setdefault("status_interval", 0.05)
        rig = Rig(StmSimulator(**kwargs))
        await rig.sim.start()
        rigs.append(rig)
        return rig

    yield factory
    for rig in rigs:
        await rig.sim.stop()


def hms(h: int, m: int, s: int) -> bytes:
    return struct.pack("<3B", h, m, s)


def feed(*times: tuple[int, int, int]) -> bytes:
    return b"".join(hms(*t) for t in times)


def nack(seq: int, code: int) -> Frame:
    return Frame(MsgType.NACK, seq, bytes([code]))


async def test_heartbeat_gets_no_reply(make_rig):
    rig = await make_rig()
    rig.send(MsgType.HEARTBEAT, 0)
    await asyncio.sleep(0.03)
    assert rig.replies() == []


async def test_time_sync_ack_and_nacks(make_rig):
    rig = await make_rig()
    assert await rig.cmd(MsgType.TIME_SYNC, 1, hms(12, 34, 56)) == Frame(MsgType.ACK, 1)
    assert rig.sim.time_of_day == dt.time(12, 34, 56)
    assert rig.sim.time_synced
    assert await rig.cmd(MsgType.TIME_SYNC, 2, b"\x01\x02") == nack(2, 1)
    assert await rig.cmd(MsgType.TIME_SYNC, 3, hms(24, 0, 0)) == nack(3, 2)
    assert rig.sim.executed == [MsgType.TIME_SYNC]


async def test_set_revolution(make_rig):
    rig = await make_rig()
    assert await rig.cmd(MsgType.CMD_SET_REVOLUTION, 1, struct.pack("<f", 2.0)) == Frame(
        MsgType.ACK, 1
    )
    assert rig.sim.revolution == pytest.approx(2.0)
    bad = (0.0, -1.0, 1.5, 11.0, float("nan"), float("inf"))
    for seq, value in enumerate(bad, start=2):
        assert await rig.cmd(MsgType.CMD_SET_REVOLUTION, seq, struct.pack("<f", value)) == nack(
            seq, 2
        )
    assert rig.sim.revolution == pytest.approx(2.0)
    assert await rig.cmd(MsgType.CMD_SET_REVOLUTION, 9, b"\x00") == nack(9, 1)


async def test_set_feed_times_replaces_schedule(make_rig):
    rig = await make_rig()
    ok = feed((8, 0, 0), (13, 0, 0), (18, 0, 0))
    assert await rig.cmd(MsgType.CMD_SET_FEED_TIMES, 1, ok) == Frame(MsgType.ACK, 1)
    assert rig.sim.feed_times == (dt.time(8), dt.time(13), dt.time(18))
    assert rig.sim.feed_times_set


async def test_invalid_feed_times_leave_schedule_unchanged(make_rig):
    rig = await make_rig()
    await rig.cmd(MsgType.CMD_SET_FEED_TIMES, 1, feed((8, 0, 0), (13, 0, 0), (18, 0, 0)))
    bad = feed((9, 0, 0), (13, 0, 0), (25, 0, 0))
    assert await rig.cmd(MsgType.CMD_SET_FEED_TIMES, 2, bad) == nack(2, 2)
    assert rig.sim.feed_times == (dt.time(8), dt.time(13), dt.time(18))
    assert await rig.cmd(MsgType.CMD_SET_FEED_TIMES, 3, b"\x00" * 8) == nack(3, 1)


async def test_spin_stop_and_queue_full(make_rig):
    rig = await make_rig(queue_capacity=3)
    for seq in (1, 2, 3):
        assert (await rig.cmd(MsgType.CMD_SPIN, seq)).type == MsgType.ACK
    assert rig.sim.queue_length == 3
    assert rig.sim.motor_running
    assert rig.sim.portions_started == 1
    assert await rig.cmd(MsgType.CMD_SPIN, 4) == nack(4, 3)
    assert await rig.cmd(MsgType.CMD_STOP, 5) == Frame(MsgType.ACK, 5)
    assert rig.sim.queue_length == 0
    assert not rig.sim.motor_running
    assert rig.sim.executed.count(MsgType.CMD_SPIN) == 3


async def test_spin_direction_and_count_payload(make_rig):
    rig = await make_rig(queue_capacity=10)
    ok = [b"", b"\x00", b"\x01", b"\x00\x03", b"\x01\x0a", b"\x00\x00"]
    for seq, payload in enumerate(ok, start=1):
        assert (await rig.cmd(MsgType.CMD_SPIN, seq, payload)).type == MsgType.ACK
    for seq, payload in enumerate([b"\x02", b"\x02\x01", b"\x00\x0b"], start=10):
        assert await rig.cmd(MsgType.CMD_SPIN, seq, payload) == nack(seq, 2)
    F, R = SpinDirection.FORWARD, SpinDirection.REVERSE
    assert rig.sim.spins == [(F, 0), (F, 0), (R, 0), (F, 3), (R, 10), (F, 0)]
    assert rig.sim.queue_length == 6


@pytest.mark.parametrize(
    ("payload", "revolution", "turns"),
    [
        (b"", 2.0, 2 * 1.25),  # forward: each sequence = 1/4 back + 1 forward
        (b"\x01", 2.0, 2.0),  # reverse: full turns back, no back-off
        (b"\x00\x03", 2.0, 3 * 1.25),  # n overrides revolution
        (b"\x01\x01", 4.0, 1.0),
    ],
)
async def test_portion_duration_by_direction_and_count(make_rig, payload, revolution, turns):
    rig = await make_rig(seconds_per_revolution=100.0)
    await rig.cmd(MsgType.CMD_SET_REVOLUTION, 1, struct.pack("<f", revolution))
    await rig.cmd(MsgType.CMD_SPIN, 2, payload)
    assert rig.sim._motor_remaining == pytest.approx(turns * 100.0, abs=1.0)


async def test_portion_duration_and_queue_progress(make_rig):
    rig = await make_rig(seconds_per_revolution=0.08)  # 0.1 s per forward sequence
    await rig.cmd(MsgType.CMD_SPIN, 1)
    await rig.cmd(MsgType.CMD_SPIN, 2)
    assert rig.sim.logic_state is LogicState.FEEDING
    await asyncio.sleep(0.3)
    assert rig.sim.queue_length == 0
    assert rig.sim.portions_started == 2
    assert rig.sim.logic_state is LogicState.WAITING


async def test_unknown_and_stm_types_from_host_get_nack_1(make_rig):
    rig = await make_rig()
    for seq, mtype in enumerate((MsgType.STATUS, MsgType.ACK, MsgType.NACK, 99), start=1):
        assert await rig.cmd(mtype, seq) == nack(seq, 1)
    assert rig.sim.executed == []


async def test_wrong_length_for_spin_and_stop(make_rig):
    rig = await make_rig()
    assert await rig.cmd(MsgType.CMD_SPIN, 1, b"\x01\x00\x00") == nack(1, 1)  # 0-2 bytes allowed
    assert await rig.cmd(MsgType.CMD_STOP, 2, b"\x01") == nack(2, 1)


async def test_duplicate_replays_reply_without_executing(make_rig):
    rig = await make_rig()
    first = await rig.cmd(MsgType.CMD_SPIN, 7)
    again = await rig.cmd(MsgType.CMD_SPIN, 7)
    assert first == again == Frame(MsgType.ACK, 7)
    assert rig.sim.portions_started == 1
    assert rig.sim.executed == [MsgType.CMD_SPIN]
    assert rig.sim.queue_length == 1


async def test_duplicate_of_nack_replays_nack(make_rig):
    rig = await make_rig(queue_capacity=1)
    await rig.cmd(MsgType.CMD_SPIN, 1)
    assert await rig.cmd(MsgType.CMD_SPIN, 2) == nack(2, 3)
    await rig.cmd(MsgType.CMD_STOP, 3)  # replaces the memory
    assert await rig.cmd(MsgType.CMD_SPIN, 2) == Frame(MsgType.ACK, 2)  # new command now


async def test_same_seq_other_type_is_not_a_duplicate(make_rig):
    rig = await make_rig()
    await rig.cmd(MsgType.CMD_SPIN, 7)
    assert (await rig.cmd(MsgType.CMD_STOP, 7)).type == MsgType.ACK
    assert rig.sim.executed == [MsgType.CMD_SPIN, MsgType.CMD_STOP]


async def test_heartbeat_does_not_disturb_dedup_memory(make_rig):
    rig = await make_rig()
    await rig.cmd(MsgType.CMD_SPIN, 7)
    rig.send(MsgType.HEARTBEAT, 0)
    await rig.cmd(MsgType.CMD_SPIN, 7)
    assert rig.sim.portions_started == 1


async def test_dedup_forgotten_after_silence(make_rig):
    rig = await make_rig(dedup_forget_after=0.1)
    await rig.cmd(MsgType.CMD_SPIN, 7)
    await asyncio.sleep(0.2)
    await rig.cmd(MsgType.CMD_SPIN, 7)
    assert rig.sim.executed == [MsgType.CMD_SPIN, MsgType.CMD_SPIN]
    assert rig.sim.queue_length == 2


async def test_drop_replies_and_ignore_frames(make_rig):
    rig = await make_rig()
    rig.sim.drop_next_replies(1)
    rig.send(MsgType.CMD_SPIN, 1)
    await asyncio.sleep(0.03)
    assert rig.replies() == []
    assert rig.sim.queue_length == 1  # executed, reply lost
    rig.sim.ignore_next_frames(1)
    rig.send(MsgType.CMD_SPIN, 2)
    await asyncio.sleep(0.03)
    assert rig.replies() == []
    assert rig.sim.queue_length == 1  # not executed


async def test_status_counter_and_fields(make_rig):
    rig = await make_rig(sensors_mm=(1, 2, 3, 4))
    await rig.cmd(MsgType.TIME_SYNC, 1, hms(10, 0, 0))
    await rig.cmd(MsgType.CMD_SET_FEED_TIMES, 2, feed((8, 0, 0), (13, 0, 0), (18, 0, 0)))
    await asyncio.sleep(0.2)
    statuses = rig.statuses()
    assert len(statuses) >= 3
    assert [s.seq for s in statuses] == list(range(len(statuses)))
    last = statuses[-1]
    assert last.logic_state is LogicState.WAITING
    assert last.time >= dt.time(10, 0, 0)
    assert last.feed_times == (dt.time(8), dt.time(13), dt.time(18))
    assert last.revolution == 1.0
    assert last.sensors_mm == (1, 2, 3, 4)


async def test_status_defaults_before_config(make_rig):
    rig = await make_rig()
    await asyncio.sleep(0.08)
    first = rig.statuses()[0]
    assert first.seq == 0
    assert first.time == dt.time(0, 0, 0)
    assert first.feed_times == (dt.time(0),) * 3


async def test_status_counter_wraps(make_rig):
    rig = await make_rig()
    rig.sim._status_seq = 255
    await asyncio.sleep(0.15)
    assert [s.seq for s in rig.statuses()][:2] == [255, 0]


async def test_corrupt_status_and_silent(make_rig):
    rig = await make_rig()
    rig.sim.corrupt_next_status()
    await asyncio.sleep(0.15)
    # first STATUS had a bad CRC and was dropped by the parser; the next ones are fine
    assert rig.statuses()
    assert rig.statuses()[0].seq >= 1
    rig.sim.silent = True
    count = len(rig.raw)
    rig.send(MsgType.CMD_SPIN, 1)
    await asyncio.sleep(0.12)
    assert len(rig.raw) == count
    assert rig.sim.queue_length == 1  # still processed


async def test_no_hb_state(make_rig):
    rig = await make_rig(no_hb_timeout=0.1)
    assert rig.sim.logic_state is LogicState.WAITING
    await asyncio.sleep(0.15)
    assert rig.sim.logic_state is LogicState.NO_HB
    assert rig.statuses()[-1].logic_state is LogicState.NO_HB
    rig.send(MsgType.HEARTBEAT, 0)
    assert rig.sim.logic_state is LogicState.WAITING


async def test_feeding_has_priority_over_no_hb(make_rig):
    rig = await make_rig(no_hb_timeout=0.05)
    await rig.cmd(MsgType.CMD_SPIN, 1)
    await asyncio.sleep(0.1)
    assert rig.sim.logic_state is LogicState.FEEDING


async def test_reset_is_a_power_cycle(make_rig):
    rig = await make_rig()
    await rig.cmd(MsgType.TIME_SYNC, 1, hms(10, 0, 0))
    await rig.cmd(MsgType.CMD_SET_FEED_TIMES, 2, feed((8, 0, 0), (13, 0, 0), (18, 0, 0)))
    await rig.cmd(MsgType.CMD_SET_REVOLUTION, 3, struct.pack("<f", 2.0))
    await rig.cmd(MsgType.CMD_SPIN, 4)
    await asyncio.sleep(0.12)
    rig.sim.reset()
    assert rig.sim.time_of_day == dt.time(0, 0, 0)
    assert rig.sim.feed_times == (dt.time(0),) * 3
    assert not rig.sim.time_synced and not rig.sim.feed_times_set
    assert rig.sim.revolution == 1.0
    assert rig.sim.queue_length == 0 and not rig.sim.motor_running
    n = len(rig.statuses())
    await asyncio.sleep(0.08)
    assert rig.statuses()[n].seq == 0
    # dedup memory cleared: same SEQ and type executes again
    await rig.cmd(MsgType.CMD_SPIN, 4)
    assert rig.sim.queue_length == 1


async def _scheduled_rig(make_rig, slots, start=(23, 59, 58), **kwargs):
    rig = await make_rig(time_scale=60.0, seconds_per_revolution=100.0, **kwargs)
    await rig.cmd(MsgType.TIME_SYNC, 1, hms(*start))
    await rig.cmd(MsgType.CMD_SET_FEED_TIMES, 2, feed(*slots))
    return rig


async def test_schedule_fires_once_on_entering_minute(make_rig):
    rig = await _scheduled_rig(make_rig, [(0, 0, 30), (12, 0, 0), (18, 0, 0)])
    await asyncio.sleep(0.2)  # 12 STM seconds: 23:59:58 -> 00:00:10
    assert rig.sim.portions_started == 1
    await asyncio.sleep(0.2)
    assert rig.sim.portions_started == 1


async def test_two_slots_same_minute_fire_once(make_rig):
    rig = await _scheduled_rig(make_rig, [(0, 0, 0), (0, 0, 40), (12, 0, 0)])
    await asyncio.sleep(0.2)
    assert rig.sim.queue_length == 1


async def test_slot_on_current_minute_does_not_fire(make_rig):
    rig = await make_rig(time_scale=60.0, seconds_per_revolution=100.0)
    await rig.cmd(MsgType.TIME_SYNC, 1, hms(23, 59, 10))
    await rig.cmd(MsgType.CMD_SET_FEED_TIMES, 2, feed((23, 59, 0), (12, 0, 0), (13, 0, 0)))
    await asyncio.sleep(0.1)
    assert rig.sim.portions_started == 0


async def test_schedule_inactive_without_time_sync(make_rig):
    rig = await make_rig(time_scale=600.0, seconds_per_revolution=100.0)
    await rig.cmd(MsgType.CMD_SET_FEED_TIMES, 1, feed((0, 1, 0), (0, 2, 0), (0, 3, 0)))
    await asyncio.sleep(0.3)  # clock passes 00:01 and more
    assert rig.sim.time_of_day > dt.time(0, 1, 0)
    assert rig.sim.portions_started == 0


async def test_schedule_inactive_without_feed_times(make_rig):
    rig = await make_rig(time_scale=60.0, seconds_per_revolution=100.0)
    await rig.cmd(MsgType.TIME_SYNC, 1, hms(23, 59, 58))
    await asyncio.sleep(0.2)
    assert rig.sim.portions_started == 0


async def test_scheduled_feeding_skipped_when_queue_full(make_rig):
    rig = await _scheduled_rig(make_rig, [(0, 0, 0), (12, 0, 0), (13, 0, 0)], queue_capacity=1)
    await rig.cmd(MsgType.CMD_SPIN, 3)
    await asyncio.sleep(0.2)
    assert rig.sim.queue_length == 1
    assert rig.sim.portions_started == 1


async def test_stop_does_not_disable_schedule(make_rig):
    rig = await _scheduled_rig(make_rig, [(0, 0, 0), (12, 0, 0), (13, 0, 0)])
    await rig.cmd(MsgType.CMD_STOP, 3)
    await asyncio.sleep(0.2)
    assert rig.sim.portions_started == 1


async def test_stop_cancels_task(make_rig):
    rig = await make_rig()
    await rig.sim.stop()
    count = len(rig.raw)
    await asyncio.sleep(0.15)
    assert len(rig.raw) == count


async def test_unjam_values_and_length(make_rig):
    rig = await make_rig()
    for seq, seconds in enumerate((0, 601), start=1):
        assert await rig.cmd(MsgType.CMD_UNJAM, seq, struct.pack("<H", seconds)) == nack(seq, 2)
    assert await rig.cmd(MsgType.CMD_UNJAM, 3, b"\x3c") == nack(3, 1)
    assert not rig.sim.unjamming
    assert (await rig.cmd(MsgType.CMD_UNJAM, 4, struct.pack("<H", 600))).type == MsgType.ACK
    assert rig.sim.unjamming
    assert rig.sim.logic_state is LogicState.UNJAMMING


async def test_unjam_aborts_running_portion_then_runs_the_queue(make_rig):
    rig = await make_rig(seconds_per_revolution=100.0, time_scale=10.0)
    await rig.cmd(MsgType.CMD_SPIN, 1)
    await rig.cmd(MsgType.CMD_SPIN, 2)
    assert rig.sim.queue_length == 2
    await rig.cmd(MsgType.CMD_UNJAM, 3, struct.pack("<H", 1))  # 0.1 s of real time
    assert rig.sim.queue_length == 1  # the running portion is dropped, not resumed
    assert not rig.sim.motor_running
    assert rig.sim.logic_state is LogicState.UNJAMMING
    await rig.cmd(MsgType.CMD_SPIN, 4)  # accepted while unjamming, waits in the queue
    assert rig.sim.queue_length == 2
    await asyncio.sleep(0.3)
    assert not rig.sim.unjamming
    assert rig.sim.motor_running
    assert rig.sim.logic_state is LogicState.FEEDING
    assert rig.sim.portions_started == 2


async def test_unjam_again_restarts_time_and_stop_ends_it(make_rig):
    rig = await make_rig(time_scale=10.0)
    await rig.cmd(MsgType.CMD_UNJAM, 1, struct.pack("<H", 2))
    await asyncio.sleep(0.1)
    await rig.cmd(MsgType.CMD_UNJAM, 2, struct.pack("<H", 2))
    assert rig.sim._unjam_remaining == pytest.approx(2.0, abs=0.3)
    await rig.cmd(MsgType.CMD_STOP, 3)
    assert not rig.sim.unjamming
    assert rig.sim.logic_state is LogicState.WAITING
