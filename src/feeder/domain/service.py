"""FeederService: the only way the UI (REST, console) acts on the feeder."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from feeder.core.eventlog import EventLog
from feeder.domain.clock import Clock
from feeder.domain.config_store import ConfigStore, FeederConfig
from feeder.domain.reconciler import Reconciler, circular_distance, seconds_of_day
from feeder.domain.state import FeederState
from feeder.link.stm_link import CommandResult, Outcome, StmLink
from feeder.protocol.messages import (
    SetFeedTimes,
    SetRevolution,
    Spin,
    SpinDirection,
    Stop,
    TimeSync,
    Unjam,
)


class GuardWindowError(RuntimeError):
    """A manual TIME_SYNC was refused because a feed time is too close."""


class ClockNotSynchronizedError(RuntimeError):
    """A manual TIME_SYNC was refused because the Raspberry Pi clock is not NTP-synced."""


@dataclass(frozen=True)
class ConfigChange:
    config: FeederConfig
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class AppliedChange:
    """A setting sent to the STM right away. ``change`` is None when it was not saved
    because the STM rejected it (NACK)."""

    change: ConfigChange | None
    result: CommandResult


class FeederService:
    def __init__(
        self,
        link: StmLink,
        store: ConfigStore,
        reconciler: Reconciler,
        state: FeederState,
        clock: Clock,
        events: EventLog,
    ) -> None:
        self._link = link
        self._store = store
        self._reconciler = reconciler
        self._state = state
        self._clock = clock
        self._events = events

    # ---- actions ---------------------------------------------------------------------------

    async def spin(
        self,
        actor: str | None = None,
        *,
        direction: SpinDirection = SpinDirection.FORWARD,
        sequences: int = 0,
    ) -> CommandResult:
        """One extra portion; REVERSE turns backwards (e.g. to clear a jam).

        ``sequences`` 1-10 overrides the saved revolution for this portion only.
        """
        result = await self._link.send(Spin(direction, sequences))
        if result.outcome is Outcome.TIMEOUT:
            # The reply may be lost while the portion is dispensed: never resend automatically.
            self._events.warn(
                "feeder", "SPIN not confirmed: check the status before retrying", actor
            )
        else:
            what = "manual feeding" if direction is SpinDirection.FORWARD else "reverse spin"
            self._events.info("feeder", f"{what}: {result.describe()}", actor)
        return result

    async def stop(self, actor: str | None = None) -> CommandResult:
        result = await self._link.send(Stop())
        self._events.info("feeder", f"stop: {result.describe()}", actor)
        return result

    async def unjam(self, seconds: int, actor: str | None = None) -> CommandResult:
        """Shake the feeder free for ``seconds``; aborts the running portion."""
        result = await self._link.send(Unjam(seconds))
        self._events.info("feeder", f"unjam: {result.describe()}", actor)
        return result

    async def sync_time(self, actor: str | None = None, *, force: bool = False) -> CommandResult:
        if not force and not self._clock.is_synchronized():
            raise ClockNotSynchronizedError("Raspberry Pi clock is not NTP-synchronized")
        now = self._clock.now()
        if not force:
            guard = self._reconciler.guard_window
            now_s = seconds_of_day(now.time())
            for t in self._store.current.feed_times:
                if circular_distance(seconds_of_day(t), now_s) <= guard:
                    raise GuardWindowError(
                        f"feed time {t:%H:%M} is within {guard:.0f} s; a TIME_SYNC now could "
                        "skip or repeat it"
                    )
        rounded = (now + dt.timedelta(microseconds=500_000)).time().replace(microsecond=0)
        result = await self._link.send(TimeSync(rounded))
        self._events.info("feeder", f"time sync: {result.describe()}", actor)
        return result

    # ---- configuration (applied to the STM by the Reconciler) ------------------------------

    def set_feed_times(self, times: Sequence[dt.time], actor: str | None = None) -> ConfigChange:
        config = self._store.update(self._store.current.replace(feed_times=tuple(times)))
        warnings = self._feed_time_warnings(config)
        listed = " ".join(f"{t:%H:%M}" for t in config.feed_times)
        self._events.info("config", f"feed times set to {listed}", actor)
        for warning in warnings:
            self._events.warn("config", warning, actor)
        return ConfigChange(config, warnings)

    def set_revolution(self, revolutions: float, actor: str | None = None) -> ConfigChange:
        config = self._store.update(self._store.current.replace(revolution=revolutions))
        self._events.info("config", f"sequences per portion set to {config.revolution:g}", actor)
        return ConfigChange(config)

    # ---- configuration sent to the STM immediately (with the STM's answer) ---------------
    # Order: validate, send, then save. The ACK marks the value as just applied, so the
    # Reconciler does not send it a second time when the saved config changes.

    async def apply_feed_times(
        self, times: Sequence[dt.time], actor: str | None = None
    ) -> AppliedChange:
        candidate = self._store.current.replace(feed_times=tuple(times))  # ConfigError
        result = await self._link.send(SetFeedTimes(candidate.feed_times))
        if result.outcome is Outcome.NACK:
            self._events.error("config", f"STM rejected the feed times: {result.describe()}", actor)
            return AppliedChange(None, result)
        return AppliedChange(self.set_feed_times(candidate.feed_times, actor), result)

    async def apply_revolution(self, revolutions: float, actor: str | None = None) -> AppliedChange:
        candidate = self._store.current.replace(revolution=revolutions)  # ConfigError
        result = await self._link.send(SetRevolution(candidate.revolution))
        if result.outcome is Outcome.NACK:
            self._events.error(
                "config", f"STM rejected the sequences per portion: {result.describe()}", actor
            )
            return AppliedChange(None, result)
        return AppliedChange(self.set_revolution(candidate.revolution, actor), result)

    async def push_config(self, actor: str | None = None) -> list[CommandResult]:
        """Send the saved feed times and revolutions to the STM now, whatever it reports."""
        config = self._store.current
        results = [
            await self._link.send(SetFeedTimes(config.feed_times)),
            await self._link.send(SetRevolution(config.revolution)),
        ]
        summary = ", ".join(r.describe() for r in results)
        self._events.info("config", f"configuration pushed to the STM: {summary}", actor)
        return results

    def _feed_time_warnings(self, config: FeederConfig) -> list[str]:
        warnings = []
        if len(set(config.feed_times)) < len(config.feed_times):
            warnings.append("two slots share a time: the STM feeds once at that time")
        return warnings

    # ---- reading ---------------------------------------------------------------------------

    @property
    def config(self) -> FeederConfig:
        return self._store.current

    def state(self) -> dict[str, Any]:
        return self._state.snapshot()

    def recent_events(self, limit: int = 100, min_level: str | None = None) -> list[Any]:
        return self._events.recent(limit, min_level)
