"""Reconciler: keeps the STM configuration equal to the desired one (docs/raspi.md §6).

On every STATUS it compares what the STM reports with ConfigStore and the local clock and
sends the missing commands. The same rule covers Raspi start, STM start and STM reset.

Safety rules (docs/raspi.md §7):
- no TIME_SYNC until the Raspberry Pi clock is NTP-synchronized,
- no TIME_SYNC within ``guard_window`` seconds of a feed time (on either clock),
- after an ACK the field is not re-checked for ``grace`` seconds (older STATUS frames),
- after a timeout or BUSY nothing is sent for ``backoff`` seconds,
- a value the STM rejected (NACK 1/2) is not resent until the desired value changes.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
from collections.abc import Callable, Iterable
from enum import StrEnum
from typing import Any, Protocol

from feeder.core.events import Event, EventBus, Topic
from feeder.core.lifecycle import Service
from feeder.domain.clock import Clock
from feeder.domain.config_store import ConfigStore
from feeder.link.stm_link import CommandResult, Outcome
from feeder.protocol.messages import (
    Command,
    NackCode,
    SetFeedTimes,
    SetRevolution,
    StatusMessage,
    TimeSync,
)

log = logging.getLogger(__name__)

DAY = 24 * 3600
REVOLUTION_TOLERANCE = 0.001


class CommandSender(Protocol):
    async def send(self, command: Command) -> CommandResult: ...


class Field(StrEnum):
    FEED_TIMES = "feed_times"
    REVOLUTION = "revolution"
    TIME = "time"


class FieldState(StrEnum):
    UNKNOWN = "unknown"  # no STATUS yet
    OK = "ok"
    MISMATCH = "mismatch"  # will be sent
    PENDING = "pending"  # sent and ACKed, waiting for a STATUS that shows it
    REJECTED = "rejected"  # STM answered NACK 1/2 for this value
    WAITING_NTP = "waiting_ntp"  # Raspberry Pi clock not synchronized yet
    GUARD = "guard"  # TIME_SYNC deferred: too close to a feed time


FIELD_OF_COMMAND: dict[type[Command], Field] = {
    SetFeedTimes: Field.FEED_TIMES,
    SetRevolution: Field.REVOLUTION,
    TimeSync: Field.TIME,
}


def seconds_of_day(t: dt.time) -> float:
    return t.hour * 3600 + t.minute * 60 + t.second + t.microsecond / 1e6


def circular_distance(a: float, b: float) -> float:
    """Distance in seconds between two times of day, across midnight."""
    d = abs(a - b) % DAY
    return min(d, DAY - d)


def _value_of(command: Command) -> Any:
    if isinstance(command, SetFeedTimes):
        return tuple(command.times)
    if isinstance(command, SetRevolution):
        return command.revolutions
    return None


def schedule_active(status: StatusMessage) -> bool:
    """All-zero feed times mean the STM has no schedule (after reset), so nothing can fire."""
    return any(t != dt.time(0, 0) for t in status.feed_times)


class Reconciler(Service):
    name = "reconciler"

    def __init__(
        self,
        link: CommandSender,
        store: ConfigStore,
        clock: Clock,
        bus: EventBus,
        *,
        max_drift: float = 2.0,
        resync_interval: float = 3600.0,
        guard_window: float = 60.0,
        grace: float = 2.5,
        backoff: float = 5.0,
    ) -> None:
        self._link = link
        self._store = store
        self._clock = clock
        self._bus = bus
        self.max_drift = max_drift
        self.resync_interval = resync_interval
        self.guard_window = guard_window
        self.grace = grace
        self.backoff = backoff

        self._status: StatusMessage | None = None
        self._status_at: float = 0.0  # monotonic time the STATUS arrived
        # field -> (until, value sent): only that value is waited for during the grace period
        self._suppress: dict[Field, tuple[float, Any]] = {}
        self._rejected: dict[Field, Any] = {}
        self._backoff_until = 0.0
        self._last_time_sync: float | None = None
        self._states: dict[Field, FieldState] = dict.fromkeys(Field, FieldState.UNKNOWN)
        self._task: asyncio.Task[None] | None = None
        self._unsubscribe: list[Callable[[], None]] = []

    # ---- lifecycle -------------------------------------------------------------------------

    async def start(self) -> None:
        self._unsubscribe = [
            self._bus.on(Topic.STATUS, self._on_status),
            self._bus.on(Topic.COMMAND, self._on_command),
            self._bus.on(Topic.CONFIG, lambda _ev: self._kick()),
        ]

    async def stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    # ---- inspection ------------------------------------------------------------------------

    def report(self) -> dict[str, Any]:
        states = {field.value: state.value for field, state in self._states.items()}
        return {**states, "in_sync": all(s is FieldState.OK for s in self._states.values())}

    @property
    def in_sync(self) -> bool:
        return all(s is FieldState.OK for s in self._states.values())

    # ---- events ----------------------------------------------------------------------------

    def _on_status(self, event: Event) -> None:
        self._status = event.payload
        self._status_at = self._clock.monotonic()
        self._kick()

    def _on_command(self, event: Event) -> None:
        # Any ACKed configuration command counts, also one sent by the user.
        result: CommandResult = event.payload
        field = FIELD_OF_COMMAND.get(type(result.command))
        if field is None or not result.ok:
            return
        now = self._clock.monotonic()
        self._suppress[field] = (now + self.grace, _value_of(result.command))
        if field is Field.TIME:
            self._last_time_sync = now

    def _kick(self) -> None:
        if self._status is None:
            return
        self._evaluate_all()  # report() is right immediately, before the pass runs
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="reconcile")

    # ---- reconciliation --------------------------------------------------------------------

    async def _run(self) -> None:
        for field in Field:
            command = self._evaluate(field)
            if command is None:
                continue
            if self._clock.monotonic() < self._backoff_until:
                self._evaluate_all()
                return
            if self._states[field] is FieldState.MISMATCH:
                log.info("STM out of sync (%s): sending %s", field.value, command.describe())
            else:
                log.info("periodic %s", command.describe())
            result = await self._link.send(command)
            if not self._handle_result(field, command, result):
                break
        self._evaluate_all()

    def _handle_result(self, field: Field, command: Command, result: CommandResult) -> bool:
        """Return True to continue with the next field."""
        if result.ok:
            self._states[field] = FieldState.PENDING
            return True
        if result.outcome is Outcome.NACK and result.nack_code in (
            NackCode.BAD_MESSAGE,
            NackCode.BAD_VALUE,
        ):
            self._rejected[field] = self._desired_value(field)
            self._states[field] = FieldState.REJECTED
            log.error("STM rejected %s (NACK %s)", command.describe(), result.nack_code)
            return True
        self._backoff_until = self._clock.monotonic() + self.backoff
        log.warning(
            "%s failed (%s), retry in %.0f s", command.describe(), result.outcome, self.backoff
        )
        return False

    def _evaluate_all(self) -> None:
        for field in Field:
            self._evaluate(field)

    def _evaluate(self, field: Field) -> Command | None:
        """Update the field state; return the command to send, if any."""
        status = self._status
        if status is None:
            self._states[field] = FieldState.UNKNOWN
            return None
        if field is Field.TIME:
            state, command = self._evaluate_time(status)
        else:
            state, command = self._evaluate_config(field, status)
        self._states[field] = state
        return command

    def _desired_value(self, field: Field) -> Any:
        config = self._store.current
        if field is Field.FEED_TIMES:
            return config.feed_times
        if field is Field.REVOLUTION:
            return config.revolution
        return None

    def _evaluate_config(
        self, field: Field, status: StatusMessage
    ) -> tuple[FieldState, Command | None]:
        desired = self._desired_value(field)
        if field is Field.FEED_TIMES:
            matches = tuple(status.feed_times) == tuple(desired)
            command: Command = SetFeedTimes(desired)
        else:
            matches = abs(status.revolution - desired) <= REVOLUTION_TOLERANCE
            command = SetRevolution(desired)
        if matches:
            self._rejected.pop(field, None)
            return FieldState.OK, None
        if field in self._rejected and self._rejected[field] == desired:
            return FieldState.REJECTED, None
        if self._suppressed(field, desired):
            return FieldState.PENDING, None
        return FieldState.MISMATCH, command

    def _evaluate_time(self, status: StatusMessage) -> tuple[FieldState, Command | None]:
        if not self._clock.is_synchronized():
            return FieldState.WAITING_NTP, None
        mono = self._clock.monotonic()
        now = self._clock.now()
        now_s = seconds_of_day(now.time())
        # The STM clock has advanced since the STATUS was sent.
        stm_s = (seconds_of_day(status.time) + (mono - self._status_at)) % DAY
        drift = circular_distance(now_s, stm_s)
        due = self._last_time_sync is None or mono - self._last_time_sync >= self.resync_interval
        if drift <= self.max_drift and not due:
            return FieldState.OK, None
        if self._suppressed(Field.TIME):
            return FieldState.PENDING, None
        if schedule_active(status):
            feed_times = set(status.feed_times) | set(self._store.current.feed_times)
            if self._near_feed_time(feed_times, (now_s, stm_s)):
                return FieldState.GUARD, None
            if drift > self.guard_window:
                self._warn_skipped_feedings(feed_times, stm_s, now_s)
        if drift <= self.max_drift:
            # Periodic resync of a clock that is still right: report OK meanwhile.
            return FieldState.OK, self._time_sync_command(now)
        return FieldState.MISMATCH, self._time_sync_command(now)

    def _near_feed_time(self, feed_times: Iterable[dt.time], moments: Iterable[float]) -> bool:
        return any(
            circular_distance(seconds_of_day(t), m) <= self.guard_window
            for t in feed_times
            for m in moments
        )

    def _warn_skipped_feedings(self, feed_times: set[dt.time], stm_s: float, now_s: float) -> None:
        forward = (now_s - stm_s) % DAY
        if forward <= DAY / 2:  # the clock jumps forward: feedings in between are lost
            crossed = [t for t in feed_times if 0 < (seconds_of_day(t) - stm_s) % DAY < forward]
            what = "skipped"
        else:  # the clock jumps back: feedings in between may repeat
            backward = DAY - forward
            crossed = [t for t in feed_times if 0 < (stm_s - seconds_of_day(t)) % DAY < backward]
            what = "may repeat"
        if crossed:
            times = ", ".join(t.strftime("%H:%M") for t in sorted(crossed))
            log.warning("TIME_SYNC moves the STM clock across feed time(s) %s: %s", times, what)

    @staticmethod
    def _time_sync_command(now: dt.datetime) -> TimeSync:
        # The STM counts whole seconds: round to the nearest one.
        rounded = now + dt.timedelta(microseconds=500_000)
        return TimeSync(rounded.time().replace(microsecond=0))

    def _suppressed(self, field: Field, desired: Any = None) -> bool:
        until, sent = self._suppress.get(field, (0.0, None))
        if field is not Field.TIME and sent != desired:
            return False  # the desired value changed after the ACK: send the new one
        return self._clock.monotonic() < until
