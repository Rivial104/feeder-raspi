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
from feeder.protocol.messages import Spin, Stop, TimeSync


class GuardWindowError(RuntimeError):
    """A manual TIME_SYNC was refused because a feed time is too close."""


class ClockNotSynchronizedError(RuntimeError):
    """A manual TIME_SYNC was refused because the Raspberry Pi clock is not NTP-synced."""


@dataclass(frozen=True)
class ConfigChange:
    config: FeederConfig
    warnings: list[str] = field(default_factory=list)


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

    async def spin(self, actor: str | None = None) -> CommandResult:
        result = await self._link.send(Spin())
        if result.outcome is Outcome.TIMEOUT:
            # The reply may be lost while the portion is dispensed: never resend automatically.
            self._events.warn(
                "feeder", "SPIN not confirmed: check the status before retrying", actor
            )
        else:
            self._events.info("feeder", f"manual feeding: {result.describe()}", actor)
        return result

    async def stop(self, actor: str | None = None) -> CommandResult:
        result = await self._link.send(Stop())
        self._events.info("feeder", f"stop: {result.describe()}", actor)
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
        self._events.info("config", f"revolutions per portion set to {config.revolution:g}", actor)
        return ConfigChange(config)

    def _feed_time_warnings(self, config: FeederConfig) -> list[str]:
        warnings = []
        now_s = seconds_of_day(self._clock.now().time())
        for t in sorted(set(config.feed_times)):
            ahead = (seconds_of_day(t) - now_s) % 86400
            if ahead < 120:
                warnings.append(
                    f"{t:%H:%M} is less than 2 minutes ahead: today's feeding may not happen"
                )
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
