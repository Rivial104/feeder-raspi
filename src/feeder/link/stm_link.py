"""StmLink: the protocol rules of docs/protocol.md on top of a byte transport.

- one command at a time, each with SEQ + 1 (random start, see docs/raspi.md §7),
- 200 ms per reply, resend the identical frame, at most ``max_attempts`` sends in total,
- HEARTBEAT every second,
- STATUS frames go to the event bus at any time, also between a command and its reply.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Any

from feeder.core.events import EventBus, Topic
from feeder.core.lifecycle import Service
from feeder.link.transport import Transport, TransportError
from feeder.protocol.frame import Frame, MsgType
from feeder.protocol.messages import (
    Command,
    Heartbeat,
    NackCode,
    ProtocolError,
    StatusMessage,
    parse_nack_code,
)
from feeder.protocol.parser import FrameParser

log = logging.getLogger(__name__)


class Outcome(StrEnum):
    ACK = "ack"
    NACK = "nack"
    TIMEOUT = "timeout"  # no reply after all attempts: the command MAY have been executed


class LinkState(StrEnum):
    CONNECTED = "connected"  # STATUS arrives on time
    STALE = "stale"  # STATUS late
    DISCONNECTED = "disconnected"  # no STATUS for a long time (or never)


@dataclass(frozen=True)
class CommandResult:
    command: Command
    outcome: Outcome
    seq: int
    attempts: int
    elapsed: float
    nack_code: int | None = None

    @property
    def ok(self) -> bool:
        return self.outcome is Outcome.ACK

    def describe(self) -> str:
        text = f"{self.command.describe()}: {self.outcome.value.upper()} (seq {self.seq}"
        text += f", {self.attempts} send{'s' if self.attempts > 1 else ''})"
        if self.nack_code is not None:
            try:
                text += f" code {self.nack_code} {NackCode(self.nack_code).name}"
            except ValueError:
                text += f" code {self.nack_code}"
        return text

    def to_dict(self) -> dict[str, Any]:
        return {
            "command": self.command.describe(),
            "outcome": self.outcome.value,
            "seq": self.seq,
            "attempts": self.attempts,
            "elapsed_ms": round(self.elapsed * 1000),
            "nack_code": self.nack_code,
        }


@dataclass
class LinkStats:
    tx_frames: int = 0
    tx_errors: int = 0
    rx_frames: int = 0
    status_rx: int = 0
    status_lost: int = 0  # gaps in the STATUS sequence counter
    status_invalid: int = 0
    stm_resets_suspected: int = 0
    acks: int = 0
    nacks: int = 0
    retries: int = 0
    timeouts: int = 0
    unexpected_frames: int = 0  # late replies, unknown types


class StmLink(Service):
    name = "stm-link"

    def __init__(
        self,
        transport: Transport,
        bus: EventBus,
        *,
        reply_timeout: float = 0.2,
        max_attempts: int = 3,
        heartbeat_interval: float = 1.0,
        stale_after: float = 2.5,
        disconnected_after: float = 5.0,
        watchdog_interval: float = 0.5,
        initial_seq: int | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self._transport = transport
        self._bus = bus
        self._reply_timeout = reply_timeout
        self._max_attempts = max_attempts
        self._heartbeat_interval = heartbeat_interval
        self._stale_after = stale_after
        self._disconnected_after = disconnected_after
        self._watchdog_interval = watchdog_interval
        self._clock = clock

        self._parser = FrameParser()
        self._seq = random.randrange(256) if initial_seq is None else initial_seq & 0xFF
        self._command_lock = asyncio.Lock()
        self._pending: tuple[int, asyncio.Future[Frame]] | None = None
        self._tasks: list[asyncio.Task[None]] = []

        self.stats = LinkStats()
        self.state = LinkState.DISCONNECTED
        self.last_status: StatusMessage | None = None
        self._last_status_at: float | None = None
        self._last_frame_at: float | None = None

    # ---- lifecycle -------------------------------------------------------------------------

    async def start(self) -> None:
        self._bus.bind(asyncio.get_running_loop())
        await self._transport.open(self._on_bytes)
        self._tasks = [
            asyncio.create_task(self._heartbeat_loop(), name="stm-heartbeat"),
            asyncio.create_task(self._watchdog_loop(), name="stm-watchdog"),
        ]

    async def stop(self) -> None:
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks = []
        await self._transport.close()

    # ---- commands --------------------------------------------------------------------------

    async def send(self, command: Command) -> CommandResult:
        """Send a command and wait for its ACK/NACK, resending the same frame on silence.

        Raises CommandValidationError for out-of-range values (nothing is sent).
        """
        if not command.expects_reply:
            raise ValueError(f"{command.describe()} gets no reply; it is sent by the link itself")
        command.validate()
        async with self._command_lock:
            result = await self._exchange(command)
        self._bus.publish(Topic.COMMAND, result)
        level = logging.INFO if result.ok else logging.WARNING
        log.log(level, "%s", result.describe())
        return result

    async def _exchange(self, command: Command) -> CommandResult:
        self._seq = (self._seq + 1) & 0xFF
        seq = self._seq
        data = command.to_frame(seq).encode()
        future: asyncio.Future[Frame] = asyncio.get_running_loop().create_future()
        self._pending = (seq, future)
        started = self._clock()
        try:
            for attempt in range(1, self._max_attempts + 1):
                if attempt > 1:
                    self.stats.retries += 1
                await self._write(data)
                try:
                    # shield: a reply to an earlier send of the same frame still counts
                    reply = await asyncio.wait_for(asyncio.shield(future), self._reply_timeout)
                except TimeoutError:
                    continue
                elapsed = self._clock() - started
                if reply.type == MsgType.ACK:
                    return CommandResult(command, Outcome.ACK, seq, attempt, elapsed)
                return CommandResult(
                    command, Outcome.NACK, seq, attempt, elapsed, parse_nack_code(reply)
                )
            self.stats.timeouts += 1
            return CommandResult(
                command, Outcome.TIMEOUT, seq, self._max_attempts, self._clock() - started
            )
        finally:
            self._pending = None
            if not future.done():
                future.cancel()

    async def _write(self, data: bytes) -> None:
        try:
            await self._transport.write(data)
            self.stats.tx_frames += 1
        except TransportError as exc:
            # Counted as a silent attempt: the caller waits for the reply timeout as usual.
            self.stats.tx_errors += 1
            log.debug("write failed: %s", exc)

    # ---- receiving -------------------------------------------------------------------------

    def _on_bytes(self, data: bytes, ts: float) -> None:
        for frame in self._parser.feed(data, ts):
            self._on_frame(frame)

    def _on_frame(self, frame: Frame) -> None:
        self.stats.rx_frames += 1
        self._last_frame_at = self._clock()
        if frame.type == MsgType.STATUS:
            self._on_status(frame)
        elif frame.type in (MsgType.ACK, MsgType.NACK):
            self._on_reply(frame)
        else:
            self.stats.unexpected_frames += 1
            log.debug("unexpected frame type %d seq %d", frame.type, frame.seq)

    def _on_status(self, frame: Frame) -> None:
        try:
            status = StatusMessage.from_frame(frame)
        except ProtocolError as exc:
            self.stats.status_invalid += 1
            log.warning("invalid STATUS: %s", exc)
            return
        previous = self.last_status
        if previous is not None:
            expected = (previous.seq + 1) & 0xFF
            if status.seq != expected:
                if status.seq == 0:
                    self.stats.stm_resets_suspected += 1
                    log.warning("STATUS counter restarted at 0: STM reset?")
                else:
                    self.stats.status_lost += (status.seq - expected) & 0xFF
        self.stats.status_rx += 1
        self.last_status = status
        self._last_status_at = self._clock()
        self._set_state(LinkState.CONNECTED)
        self._bus.publish(Topic.STATUS, status)

    def _on_reply(self, frame: Frame) -> None:
        pending = self._pending
        if pending is None or pending[0] != frame.seq or pending[1].done():
            self.stats.unexpected_frames += 1
            log.debug("reply for seq %d not awaited", frame.seq)
            return
        if frame.type == MsgType.ACK:
            self.stats.acks += 1
        else:
            try:
                parse_nack_code(frame)
            except ProtocolError as exc:
                self.stats.unexpected_frames += 1
                log.warning("invalid NACK: %s", exc)
                return
            self.stats.nacks += 1
        pending[1].set_result(frame)

    # ---- periodic tasks --------------------------------------------------------------------

    async def _heartbeat_loop(self) -> None:
        data = Heartbeat().to_frame(0).encode()
        while True:
            await self._write(data)
            await asyncio.sleep(self._heartbeat_interval)

    async def _watchdog_loop(self) -> None:
        while True:
            await asyncio.sleep(self._watchdog_interval)
            self._set_state(self._compute_state())

    def _compute_state(self) -> LinkState:
        if self._last_status_at is None:
            return LinkState.DISCONNECTED
        age = self._clock() - self._last_status_at
        if age <= self._stale_after:
            return LinkState.CONNECTED
        if age <= self._disconnected_after:
            return LinkState.STALE
        return LinkState.DISCONNECTED

    def _set_state(self, state: LinkState) -> None:
        if state is self.state:
            return
        old, self.state = self.state, state
        level = logging.INFO if state is LinkState.CONNECTED else logging.WARNING
        log.log(level, "STM link %s -> %s", old.value, state.value)
        self._bus.publish(Topic.LINK, self.snapshot())

    # ---- inspection ------------------------------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        now = self._clock()
        parser = self._parser.stats
        return {
            "state": self.state.value,
            "transport_open": self._transport.is_open,
            "last_status_age_s": (
                None if self._last_status_at is None else round(now - self._last_status_at, 1)
            ),
            "last_frame_age_s": (
                None if self._last_frame_at is None else round(now - self._last_frame_at, 1)
            ),
            **asdict(self.stats),
            "crc_errors": parser.crc_errors,
            "oversize_frames": parser.oversize,
            "frame_timeouts": parser.timeouts,
            "discarded_bytes": parser.discarded_bytes,
        }
