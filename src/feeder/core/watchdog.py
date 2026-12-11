"""LoopWatchdog: notices when the asyncio event loop stops responding and logs where it is stuck.

Everything time-critical (STM heartbeat, web server, WebSocket) runs on the event loop, so a
blocked loop looks like "the page hangs on connecting" while the process is still alive. A
separate thread pings the loop every second; after ``threshold`` seconds without an answer it
logs an error with the stack of every thread (faulthandler), once per stall.
"""

from __future__ import annotations

import asyncio
import faulthandler
import logging
import sys
import threading
import time
from typing import TextIO

from feeder.core.lifecycle import Service

log = logging.getLogger(__name__)


class LoopWatchdog(Service):
    name = "watchdog"

    def __init__(
        self, *, threshold: float = 5.0, interval: float = 1.0, stream: TextIO | None = None
    ) -> None:
        self._threshold = threshold
        self._interval = interval
        self._stream = stream
        self._loop: asyncio.AbstractEventLoop | None = None
        self._last_beat = time.monotonic()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.stalls = 0

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._last_beat = time.monotonic()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="loop-watchdog", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, 2.0)
            self._thread = None

    def _beat(self) -> None:
        self._last_beat = time.monotonic()

    def _run(self) -> None:
        stalled_since: float | None = None
        while not self._stop.wait(self._interval):
            loop = self._loop
            if loop is None or loop.is_closed():
                return
            try:
                loop.call_soon_threadsafe(self._beat)
            except RuntimeError:  # loop closed during shutdown
                return
            silent = time.monotonic() - self._last_beat
            if silent > self._threshold and stalled_since is None:
                stalled_since = self._last_beat
                self.stalls += 1
                log.error(
                    "event loop blocked for %.1f s: web, WebSocket and STM heartbeat are stalled;"
                    " stacks of all threads follow",
                    silent,
                )
                stream = self._stream or sys.stderr
                try:
                    stream.flush()
                    faulthandler.dump_traceback(file=stream, all_threads=True)
                except (AttributeError, OSError, ValueError) as exc:  # no file descriptor
                    log.error("cannot dump thread stacks: %s", exc)
            elif silent <= self._threshold and stalled_since is not None:
                log.warning(
                    "event loop responsive again after %.1f s", self._last_beat - stalled_since
                )
                stalled_since = None
