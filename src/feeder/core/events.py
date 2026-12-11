"""In-process publish/subscribe bus shared by all components."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from types import TracebackType
from typing import Any

log = logging.getLogger(__name__)


class Topic(StrEnum):
    """Well-known event topics."""

    STATUS = "status"
    LINK = "link"
    CONFIG = "config"
    LOG = "log"
    COMMAND = "command"


@dataclass(frozen=True)
class Event:
    """A single published message."""

    topic: str
    payload: Any
    ts: float


class SubscriptionClosed(Exception):  # noqa: N818
    """Raised by Subscription.get() once the subscription is closed."""


class Subscription:
    """Bounded async queue of events; the oldest event is dropped on overflow."""

    def __init__(
        self,
        topics: frozenset[str],
        maxsize: int,
        on_close: Callable[[Subscription], None] | None = None,
    ) -> None:
        self.topics = topics
        self.maxsize = max(1, maxsize)
        self.dropped = 0
        self._queue: deque[Event] = deque()
        self._wakeup = asyncio.Event()
        self._closed = False
        self._on_close = on_close

    def _offer(self, event: Event) -> None:
        """Enqueue an event without blocking (loop thread only)."""
        if self._closed:
            return
        if len(self._queue) >= self.maxsize:
            self._queue.popleft()
            self.dropped += 1
        self._queue.append(event)
        self._wakeup.set()

    async def get(self) -> Event:
        """Wait for the next event; raise SubscriptionClosed after close()."""
        while True:
            if self._closed:
                raise SubscriptionClosed
            if self._queue:
                return self._queue.popleft()
            self._wakeup.clear()
            await self._wakeup.wait()

    def close(self) -> None:
        """Stop iteration and detach from the bus. Idempotent."""
        if self._closed:
            return
        self._closed = True
        self._queue.clear()
        self._wakeup.set()
        if self._on_close is not None:
            self._on_close(self)

    @property
    def closed(self) -> bool:
        return self._closed

    def __aiter__(self) -> Subscription:
        return self

    async def __anext__(self) -> Event:
        try:
            return await self.get()
        except SubscriptionClosed:
            raise StopAsyncIteration from None

    def __enter__(self) -> Subscription:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


class EventBus:
    """Thread-safe pub/sub: inline callbacks plus bounded async subscriptions."""

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._loop = loop
        self._callbacks: list[tuple[str, Callable[[Event], None]]] = []
        self._subs: list[Subscription] = []

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """Set the loop on which events are dispatched."""
        self._loop = loop

    def _autobind(self) -> None:
        if self._loop is None:
            with contextlib.suppress(RuntimeError):
                self._loop = asyncio.get_running_loop()

    def on(self, topic: str, callback: Callable[[Event], None]) -> Callable[[], None]:
        """Register an inline callback; returns an unsubscribe function."""
        self._autobind()
        entry = (str(topic), callback)
        self._callbacks.append(entry)

        def unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._callbacks.remove(entry)

        return unsubscribe

    def subscribe(self, *topics: str, maxsize: int = 100) -> Subscription:
        """Create an async subscription; no topics means all topics."""
        self._autobind()
        sub = Subscription(frozenset(str(t) for t in topics), maxsize, self._remove_sub)
        self._subs.append(sub)
        return sub

    def _remove_sub(self, sub: Subscription) -> None:
        with contextlib.suppress(ValueError):
            self._subs.remove(sub)

    def publish(self, topic: str, payload: Any) -> None:
        """Publish an event; never blocks and may be called from any thread."""
        self._autobind()
        event = Event(str(topic), payload, time.time())
        loop = self._loop
        if loop is None:
            self._dispatch_callbacks(event)
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._dispatch(event)
            return
        try:
            loop.call_soon_threadsafe(self._dispatch, event)
        except RuntimeError:
            log.debug("event dropped, loop is closed: %s", event.topic)

    def _dispatch_callbacks(self, event: Event) -> None:
        for topic, callback in list(self._callbacks):
            if topic != event.topic:
                continue
            try:
                callback(event)
            except Exception:
                log.exception("event callback failed for topic %s", event.topic)

    def _dispatch(self, event: Event) -> None:
        self._dispatch_callbacks(event)
        for sub in list(self._subs):
            if not sub.topics or event.topic in sub.topics:
                sub._offer(event)
