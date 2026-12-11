"""MjpegPreview: JPEG frames of the lores stream for browsers.

Encodes only while somebody watches (Pi 5 has no hardware JPEG encoder), at most
``fps`` times per second, in its own thread. Every viewer gets the newest JPEG when it is
ready for one; a slow viewer skips frames instead of queueing them.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import AsyncIterator
from typing import Any

from feeder.camera.base import CameraFrame, FrameSink
from feeder.camera.jpeg import encode_lores, encode_main
from feeder.core.lifecycle import Service

log = logging.getLogger(__name__)


class MjpegPreview(FrameSink, Service):
    name = "preview"

    def __init__(self, fps: float = 10.0, quality: int = 75, snapshot_quality: int = 90) -> None:
        self._interval = 1.0 / fps
        self._quality = quality
        self._snapshot_quality = snapshot_quality
        self._latest: CameraFrame | None = None  # written by the camera thread
        self._watching = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        # loop-thread state
        self._jpeg: bytes | None = None
        self._version = 0
        self._changed = asyncio.Event()
        self.viewers = 0
        self.encoded = 0
        self.encode_ms = 0.0

    # ---- Service ---------------------------------------------------------------------------

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._changed = asyncio.Event()
        self._stop.clear()
        self._thread = threading.Thread(target=self._encoder, name="preview", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        self._stop.set()
        self._watching.set()  # wake the thread
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, 2.0)
            self._thread = None
        self._changed.set()  # release waiting viewers

    # ---- FrameSink (camera thread) ---------------------------------------------------------

    def offer(self, frame: CameraFrame) -> None:
        self._latest = frame

    # ---- encoder thread --------------------------------------------------------------------

    def _encoder(self) -> None:
        last_seq = -1
        while not self._stop.is_set():
            if not self._watching.wait(0.5):
                continue
            started = time.monotonic()
            frame = self._latest
            if frame is not None and frame.seq != last_seq:
                try:
                    jpeg = encode_lores(frame, self._quality)
                except Exception:
                    log.exception("preview encoding failed")
                    self._stop.wait(1.0)
                    continue
                last_seq = frame.seq
                took = time.monotonic() - started
                self.encode_ms = (
                    took * 1000 if self.encoded == 0 else (0.9 * self.encode_ms + 0.1 * took * 1000)
                )
                self.encoded += 1
                loop = self._loop
                if loop is not None and not loop.is_closed():
                    try:
                        loop.call_soon_threadsafe(self._publish, jpeg)
                    except RuntimeError:  # loop closing
                        return
            self._stop.wait(max(0.0, self._interval - (time.monotonic() - started)))

    def _publish(self, jpeg: bytes) -> None:
        self._jpeg = jpeg
        self._version += 1
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()

    # ---- viewers (loop thread) -------------------------------------------------------------

    async def subscribe(self) -> AsyncIterator[bytes]:
        """Yield JPEG frames until the consumer stops iterating or the preview stops."""
        self.viewers += 1
        if self.viewers == 1:
            self._jpeg = None  # cached from an earlier viewer, possibly hours old
        self._watching.set()
        try:
            seen = -1
            while not self._stop.is_set():
                if self._jpeg is not None and self._version != seen:
                    seen = self._version
                    yield self._jpeg
                    continue
                await self._changed.wait()
        finally:
            self.viewers -= 1
            if self.viewers == 0:
                self._watching.clear()

    async def snapshot(self) -> bytes | None:
        """Full-resolution JPEG of the newest main frame, or None before the first frame."""
        frame = self._latest
        if frame is None:
            return None
        return await asyncio.to_thread(encode_main, frame, self._snapshot_quality)

    def stats(self) -> dict[str, Any]:
        return {
            "viewers": self.viewers,
            "preview_frames": self.encoded,
            "preview_encode_ms": round(self.encode_ms, 1),
        }
