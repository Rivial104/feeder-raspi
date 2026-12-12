"""Simulated STM32 firmware: same protocol behaviour, no hardware.

Implements ``SimulatedDevice`` (see ``feeder.link.sim_transport``). Everything runs on the
event loop thread. Protocol timings (status interval, NO_HB, dedup forgetting, reply delay)
use real loop time; ``time_scale`` only speeds up the STM time-of-day clock and the portion
duration.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import math
import struct
from collections import deque
from collections.abc import Callable

from feeder.protocol.frame import Frame, MsgType
from feeder.protocol.messages import (
    MAX_SEQUENCES,
    MAX_UNJAM_SECONDS,
    LogicState,
    NackCode,
    SpinDirection,
    StatusMessage,
)
from feeder.protocol.parser import FrameParser

log = logging.getLogger(__name__)

TICK = 0.02  # seconds of real time between internal updates
_DAY = 24 * 3600
_ZERO = dt.time(0, 0, 0)
BACK_OFF = 0.25  # turns back before each forward turn of a feeding sequence
_COMMANDS = {
    MsgType.TIME_SYNC,
    MsgType.CMD_SPIN,
    MsgType.CMD_SET_REVOLUTION,
    MsgType.CMD_SET_FEED_TIMES,
    MsgType.CMD_STOP,
    MsgType.CMD_UNJAM,
}


class StmSimulator:
    """Behavioural model of the STM32 firmware.

    ``queue_capacity`` counts every unfinished portion, INCLUDING the one currently running
    (confirmed on the real STM: the 4th quick CMD_SPIN gets NACK 3). With the default 3, the
    running portion plus two waiting ones fill it and the next CMD_SPIN gets NACK 3.
    """

    def __init__(
        self,
        *,
        status_interval: float = 1.0,
        reply_delay: float = 0.005,
        no_hb_timeout: float = 5.0,
        dedup_forget_after: float = 5.0,
        seconds_per_revolution: float = 6.0,
        queue_capacity: int = 3,
        time_scale: float = 1.0,
        sensors_mm: tuple[int, int, int, int] = (120, 120, 120, 120),
    ) -> None:
        self.status_interval = status_interval
        self.reply_delay = reply_delay
        self.no_hb_timeout = no_hb_timeout
        self.dedup_forget_after = dedup_forget_after
        self.seconds_per_revolution = seconds_per_revolution
        self.queue_capacity = queue_capacity
        self.time_scale = time_scale
        self.sensors_mm = sensors_mm

        self.silent = False
        self.executed: list[MsgType] = []
        self.portions_started = 0
        self.spins: list[tuple[SpinDirection, int]] = []  # every accepted CMD_SPIN (dir, n)

        self._to_host: Callable[[bytes], None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None
        self._parser = FrameParser()
        self._drop_replies = 0
        self._ignore_frames = 0
        self._corrupt_status = False
        self._timers: set[asyncio.TimerHandle] = set()
        self._reset_state(0.0)

    # ---- SimulatedDevice -------------------------------------------------------------------

    def connect(self, to_host: Callable[[bytes], None]) -> None:
        self._to_host = to_host

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._reset_state(self._loop.time())
        self._task = asyncio.create_task(self._run(), name="stm-simulator")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for handle in self._timers:
            handle.cancel()
        self._timers.clear()

    def receive(self, data: bytes) -> None:
        now = self._now()
        for frame in self._parser.feed(data, now):
            if self._ignore_frames > 0:
                self._ignore_frames -= 1
                continue
            self._handle_frame(frame, now)

    # ---- fault injection -------------------------------------------------------------------

    def drop_next_replies(self, n: int) -> None:
        """Execute the next ``n`` replies' commands normally but never send the reply."""
        self._drop_replies = n

    def ignore_next_frames(self, n: int) -> None:
        """Lose the next ``n`` incoming frames before processing (not executed)."""
        self._ignore_frames = n

    def corrupt_next_status(self) -> None:
        """Send the next STATUS with a bad CRC."""
        self._corrupt_status = True

    def reset(self) -> None:
        """Power cycle: all configuration and state is lost."""
        self._reset_state(self._now())

    # ---- observability ---------------------------------------------------------------------

    @property
    def time_of_day(self) -> dt.time:
        secs = int(self._clock_seconds()) % _DAY
        return dt.time(secs // 3600, secs // 60 % 60, secs % 60)

    @property
    def feed_times(self) -> tuple[dt.time, dt.time, dt.time]:
        return self._feed_times

    @property
    def revolution(self) -> float:
        return self._revolution

    @property
    def queue_length(self) -> int:
        """Unfinished portions, including the running one."""
        return len(self._queue)

    @property
    def motor_running(self) -> bool:
        return self._motor_remaining > 0

    @property
    def unjamming(self) -> bool:
        return self._unjam_remaining > 0

    @property
    def logic_state(self) -> LogicState:
        if self.unjamming:
            return LogicState.UNJAMMING
        if self.motor_running:
            return LogicState.FEEDING
        if self._now() - self._last_frame_at > self.no_hb_timeout:
            return LogicState.NO_HB
        return LogicState.WAITING

    @property
    def time_synced(self) -> bool:
        return self._time_synced

    @property
    def feed_times_set(self) -> bool:
        return self._feed_times_set

    # ---- internals -------------------------------------------------------------------------

    def _now(self) -> float:
        if self._loop is None:
            self._loop = asyncio.get_running_loop()
        return self._loop.time()

    def _reset_state(self, now: float) -> None:
        self._clock_base = 0.0
        self._clock_ref = now
        self._time_synced = False
        self._feed_times_set = False
        self._feed_times = (_ZERO, _ZERO, _ZERO)
        self._revolution = 1.0
        # Unfinished portions (direction, sequences; 0 = revolution), the running one first.
        self._queue: deque[tuple[SpinDirection, int]] = deque()
        self._motor_remaining = 0.0  # STM seconds
        self._unjam_remaining = 0.0  # STM seconds
        self._status_seq = 0
        self._next_status_at = now + self.status_interval
        self._last_frame_at = now
        self._last_tick = now
        self._last_minute = 0
        self._memory: tuple[int, int, Frame] | None = None
        self._parser.reset()

    def _clock_seconds(self) -> float:
        return self._clock_base + (self._now() - self._clock_ref) * self.time_scale

    def _minute_index(self) -> int:
        return int(self._clock_seconds()) // 60 % (_DAY // 60)

    def _set_clock(self, h: int, m: int, s: int) -> None:
        self._clock_base = float(h * 3600 + m * 60 + s)
        self._clock_ref = self._now()
        self._time_synced = True
        self._last_minute = self._minute_index()

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(TICK)
            self._tick()

    def _tick(self) -> None:
        now = self._now()
        dt_real = now - self._last_tick
        self._last_tick = now
        if self._memory is not None and now - self._last_frame_at > self.dedup_forget_after:
            self._memory = None
        self._advance_motor(dt_real * self.time_scale)
        self._run_schedule()
        if now >= self._next_status_at:
            self._next_status_at += self.status_interval
            self._send_status()

    def _advance_motor(self, stm_dt: float) -> None:
        if self._unjam_remaining > 0:
            self._unjam_remaining -= stm_dt
            if self._unjam_remaining <= 0:
                self._unjam_remaining = 0.0
                self._start_next()  # queued portions run after unjamming
            return
        if self._motor_remaining <= 0:
            return
        self._motor_remaining -= stm_dt
        if self._motor_remaining <= 0:
            self._motor_remaining = 0.0
            self._queue.popleft()
            self._start_next()

    def _start_next(self) -> None:
        if self._motor_remaining <= 0 and self._unjam_remaining <= 0 and self._queue:
            direction, sequences = self._queue[0]
            turns = sequences or round(self._revolution)  # revolution read when a portion starts
            if direction is SpinDirection.FORWARD:
                turns *= 1 + BACK_OFF
            self._motor_remaining = max(turns * self.seconds_per_revolution, 1e-9)
            self.portions_started += 1

    def _enqueue(
        self, direction: SpinDirection = SpinDirection.FORWARD, sequences: int = 0
    ) -> bool:
        if len(self._queue) >= self.queue_capacity:
            return False
        self._queue.append((direction, sequences))
        self._start_next()
        return True

    def _run_schedule(self) -> None:
        current = self._minute_index()
        last = self._last_minute
        if current == last:
            return
        self._last_minute = current
        if not (self._time_synced and self._feed_times_set):
            return
        # Walk the entered minutes (bounded to one day, handles midnight wrap).
        steps = (current - last) % (_DAY // 60) or 1
        entered = {(last + i) % (_DAY // 60) for i in range(1, min(steps, _DAY // 60) + 1)}
        slots = {t.hour * 60 + t.minute for t in self._feed_times}
        for _minute in sorted(entered & slots):
            if not self._enqueue():
                log.info("scheduled feeding skipped: queue full")

    # ---- frames ----------------------------------------------------------------------------

    def _handle_frame(self, frame: Frame, now: float) -> None:
        if self._memory is not None and now - self._last_frame_at > self.dedup_forget_after:
            self._memory = None
        self._last_frame_at = now
        if frame.type == MsgType.HEARTBEAT:
            return
        mem = self._memory
        if mem is not None and mem[0] == frame.seq and mem[1] == frame.type:
            self._send_reply(mem[2])
            return
        reply = self._execute(frame)
        self._memory = (frame.seq, frame.type, reply)
        self._send_reply(reply)

    def _nack(self, seq: int, code: NackCode) -> Frame:
        return Frame(int(MsgType.NACK), seq, bytes([int(code)]))

    def _execute(self, frame: Frame) -> Frame:
        seq, payload = frame.seq, frame.payload
        ack = Frame(int(MsgType.ACK), seq)
        if frame.type not in _COMMANDS:
            return self._nack(seq, NackCode.BAD_MESSAGE)
        mtype = MsgType(frame.type)
        expected = {
            MsgType.TIME_SYNC: 3,
            MsgType.CMD_SPIN: 0,
            MsgType.CMD_SET_REVOLUTION: 4,
            MsgType.CMD_SET_FEED_TIMES: 9,
            MsgType.CMD_STOP: 0,
            MsgType.CMD_UNJAM: 2,
        }[mtype]
        if len(payload) != expected and not (mtype == MsgType.CMD_SPIN and len(payload) <= 2):
            return self._nack(seq, NackCode.BAD_MESSAGE)

        if mtype == MsgType.TIME_SYNC:
            try:
                dt.time(*payload)
            except ValueError:
                return self._nack(seq, NackCode.BAD_VALUE)
            self._set_clock(*payload)
        elif mtype == MsgType.CMD_SPIN:
            sequences = payload[1] if len(payload) == 2 else 0
            try:
                direction = SpinDirection(payload[0]) if payload else SpinDirection.FORWARD
            except ValueError:
                return self._nack(seq, NackCode.BAD_VALUE)
            if sequences > MAX_SEQUENCES:
                return self._nack(seq, NackCode.BAD_VALUE)
            if not self._enqueue(direction, sequences):
                return self._nack(seq, NackCode.BUSY)
            self.spins.append((direction, sequences))
        elif mtype == MsgType.CMD_SET_REVOLUTION:
            (value,) = struct.unpack("<f", payload)
            if not math.isfinite(value) or value != int(value) or not 1 <= value <= MAX_SEQUENCES:
                return self._nack(seq, NackCode.BAD_VALUE)
            self._revolution = value
        elif mtype == MsgType.CMD_SET_FEED_TIMES:
            try:
                times = tuple(dt.time(*payload[i : i + 3]) for i in (0, 3, 6))
            except ValueError:
                return self._nack(seq, NackCode.BAD_VALUE)
            self._feed_times = (times[0], times[1], times[2])
            self._feed_times_set = True
            self._last_minute = self._minute_index()
        elif mtype == MsgType.CMD_UNJAM:
            (seconds,) = struct.unpack("<H", payload)
            if not 1 <= seconds <= MAX_UNJAM_SECONDS:
                return self._nack(seq, NackCode.BAD_VALUE)
            if self._motor_remaining > 0:  # the running portion is aborted, not resumed
                self._motor_remaining = 0.0
                self._queue.popleft()
            self._unjam_remaining = float(seconds)  # a new UNJAM restarts the time
        else:  # CMD_STOP
            self._motor_remaining = 0.0
            self._unjam_remaining = 0.0
            self._queue.clear()
        self.executed.append(mtype)
        log.debug("simulated STM executed %s", mtype.name)
        return ack

    def _send_reply(self, reply: Frame) -> None:
        if self._drop_replies > 0:
            self._drop_replies -= 1
            return
        data = reply.encode()
        loop = self._loop or asyncio.get_running_loop()
        handle: asyncio.TimerHandle | None = None

        def fire() -> None:
            self._timers.discard(handle)  # type: ignore[arg-type]
            self._emit(data)

        handle = loop.call_later(self.reply_delay, fire)
        self._timers.add(handle)

    def _send_status(self) -> None:
        msg = StatusMessage(
            seq=self._status_seq,
            logic_state=self.logic_state,
            time=self.time_of_day,
            feed_times=self._feed_times,
            revolution=self._revolution,
            sensors_mm=self.sensors_mm,
        )
        self._status_seq = (self._status_seq + 1) & 0xFF
        data = bytearray(msg.to_frame().encode())
        if self._corrupt_status:
            self._corrupt_status = False
            data[-1] ^= 0xFF
        self._emit(bytes(data))

    def _emit(self, data: bytes) -> None:
        if self.silent or self._to_host is None:
            return
        self._to_host(data)
