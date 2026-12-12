"""FeederState: the current picture of the feeder for the UI, plus feeding events."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

from feeder.core.eventlog import EventLog
from feeder.core.events import Event, EventBus, Topic
from feeder.core.lifecycle import Service
from feeder.domain.clock import Clock
from feeder.domain.config_store import ConfigStore
from feeder.domain.reconciler import Reconciler, seconds_of_day
from feeder.link.stm_link import CommandResult, StmLink
from feeder.protocol.messages import LogicState, Spin, SpinDirection, StatusMessage

MANUAL_FEED_WINDOW = 3.0  # a feeding that starts this soon after an ACKed SPIN is manual


def status_to_dict(status: StatusMessage) -> dict[str, Any]:
    return {
        "seq": status.seq,
        "logic_state": status.logic_state.name,
        "time": status.time.strftime("%H:%M:%S"),
        "feed_times": [t.strftime("%H:%M") for t in status.feed_times],
        "revolution": round(status.revolution, 3),
        "sensors_mm": list(status.sensors_mm),
    }


def next_feeding(feed_times: tuple[dt.time, ...], now: dt.datetime) -> dict[str, Any]:
    now_s = seconds_of_day(now.time())

    def wait(t: dt.time) -> float:
        return (seconds_of_day(t) - now_s) % 86400 or 86400  # right now -> tomorrow

    t = min(set(feed_times), key=wait)
    return {"time": t.strftime("%H:%M"), "in_s": int(wait(t))}


class FeederState(Service):
    """Watches STATUS and turns logic_state transitions into log entries."""

    name = "feeder-state"

    def __init__(
        self,
        bus: EventBus,
        link: StmLink,
        store: ConfigStore,
        reconciler: Reconciler,
        clock: Clock,
        events: EventLog,
    ) -> None:
        self._bus = bus
        self._link = link
        self._store = store
        self._reconciler = reconciler
        self._clock = clock
        self._events = events
        self._last_spin_ack: float | None = None
        self._last_spin_reverse = False
        self._feeding_since: float | None = None
        self._unjam_since: float | None = None
        self._previous: LogicState | None = None
        self._unsubscribe: list[Callable[[], None]] = []

    async def start(self) -> None:
        self._unsubscribe = [
            self._bus.on(Topic.STATUS, self._on_status),
            self._bus.on(Topic.COMMAND, self._on_command),
        ]

    async def stop(self) -> None:
        for unsubscribe in self._unsubscribe:
            unsubscribe()
        self._unsubscribe = []

    def _on_command(self, event: Event) -> None:
        result: CommandResult = event.payload
        if isinstance(result.command, Spin) and result.ok:
            self._last_spin_ack = self._clock.monotonic()
            self._last_spin_reverse = result.command.direction is SpinDirection.REVERSE

    def _on_status(self, event: Event) -> None:
        state = event.payload.logic_state
        previous, self._previous = self._previous, state
        if previous is None or state is previous:
            return
        now = self._clock.monotonic()
        if state is LogicState.FEEDING:
            self._feeding_since = now
            manual = (
                self._last_spin_ack is not None and now - self._last_spin_ack <= MANUAL_FEED_WINDOW
            )
            kind = "schedule"
            if manual:
                kind = "manual, reverse" if self._last_spin_reverse else "manual"
            self._events.info("feeder", f"feeding started ({kind})")
        elif previous is LogicState.FEEDING:
            took = _took(self._feeding_since, now)
            if state is LogicState.UNJAMMING:  # the STM drops the running portion
                self._events.warn("feeder", f"feeding interrupted{took}: portion not finished")
            else:
                self._events.info("feeder", f"feeding finished{took}")
            self._feeding_since = None
        if state is LogicState.UNJAMMING:
            self._unjam_since = now
            self._events.info("feeder", "unjamming started")
        elif previous is LogicState.UNJAMMING:
            self._events.info("feeder", f"unjamming finished{_took(self._unjam_since, now)}")
            self._unjam_since = None
        if state is LogicState.NO_HB:
            self._events.warn("feeder", "STM reports NO_HB: it does not hear the Raspberry Pi")
        elif previous is LogicState.NO_HB:
            self._events.info("feeder", "STM hears the Raspberry Pi again")
        if state is LogicState.EMPTY:
            self._events.warn("feeder", "STM reports the hopper is empty")

    def snapshot(self) -> dict[str, Any]:
        status = self._link.last_status
        now = self._clock.now()
        config = self._store.current
        return {
            "stm": None if status is None else status_to_dict(status),
            "link": self._link.snapshot(),
            "config": config.to_dict(),
            "sync": self._reconciler.report(),
            "clock": {
                "raspi": now.strftime("%H:%M:%S"),
                "ntp_synchronized": self._clock.is_synchronized(),
            },
            "next_feeding": next_feeding(config.feed_times, now),
        }


def _took(since: float | None, now: float) -> str:
    return "" if since is None else f" after {now - since:.0f} s"
