"""FrameHub: hands every captured frame to all sinks without letting one slow the others."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from feeder.camera.base import CameraFrame, FrameSink

log = logging.getLogger(__name__)

STALE_AFTER = 2.0  # seconds without a frame before the reported fps drops to 0


class FrameHub:
    def __init__(self) -> None:
        self._sinks: list[FrameSink] = []
        self._lock = threading.Lock()
        self.frames = 0
        self.fps = 0.0  # measured, exponential moving average
        self.last_frame: CameraFrame | None = None
        self._last_ts: float | None = None

    def add_sink(self, sink: FrameSink) -> None:
        with self._lock:
            self._sinks.append(sink)

    def remove_sink(self, sink: FrameSink) -> None:
        with self._lock:
            if sink in self._sinks:
                self._sinks.remove(sink)

    def restart_timing(self) -> None:
        """Forget the previous frame time (camera reopened), so the gap is not averaged in."""
        self._last_ts = None
        self.fps = 0.0

    def publish(self, frame: CameraFrame) -> None:
        """Called on the capture thread for every frame."""
        self.frames += 1
        if self._last_ts is not None and frame.timestamp > self._last_ts:
            instant = 1.0 / (frame.timestamp - self._last_ts)
            self.fps = instant if self.fps == 0 else 0.9 * self.fps + 0.1 * instant
        self._last_ts = frame.timestamp
        self.last_frame = frame
        with self._lock:
            sinks = list(self._sinks)
        for sink in sinks:
            try:
                sink.offer(frame)
            except Exception:
                log.exception("frame sink %s failed", sink.name)

    def stats(self) -> dict[str, Any]:
        age = None if self._last_ts is None else time.monotonic() - self._last_ts
        fps = self.fps if age is not None and age < STALE_AFTER else 0.0
        return {
            "frames": self.frames,
            "fps": round(fps, 1),
            "last_frame_age_s": None if age is None else round(age, 1),
        }
