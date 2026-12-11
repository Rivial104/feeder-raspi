"""CaptureService: motion-triggered photos from the camera (stage 10.1).

Runs the MotionDetector on the lores Y plane a few times per second in its own thread.
Consecutive motion is grouped into an *event*: during an event at most one full-resolution
photo (+ a lores thumbnail) is saved every ``capture_interval_s``, up to ``max_per_event``;
the event ends after ``quiet_s`` without motion. Outside ``active_hours`` nothing is analysed.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from feeder.camera.base import CameraFrame, FrameSink
from feeder.camera.jpeg import encode_lores, encode_main, yuv420_planes
from feeder.core.eventlog import EventLog
from feeder.core.lifecycle import Service
from feeder.settings import CaptureSettings
from feeder.vision.motion import MotionDetector, MotionResult
from feeder.vision.store import Capture, CaptureStore

log = logging.getLogger(__name__)

THUMB_QUALITY = 70


def parse_active_hours(text: str) -> tuple[dt.time, dt.time] | None:
    """ "06:00-20:00" -> (06:00, 20:00); "" -> None (always). The range may wrap midnight."""
    text = text.strip()
    if not text:
        return None
    try:
        start, end = (dt.time.fromisoformat(part.strip()) for part in text.split("-"))
    except ValueError as exc:
        raise ValueError(f"active_hours must look like 06:00-20:00, got {text!r}") from exc
    if start == end:
        raise ValueError('active_hours: start and end must differ (use "" for always)')
    return start, end


def in_hours(hours: tuple[dt.time, dt.time] | None, now: dt.time) -> bool:
    if hours is None:
        return True
    start, end = hours
    if start < end:
        return start <= now < end
    return now >= start or now < end  # wraps midnight, e.g. 22:00-04:00


@dataclass
class _Event:
    id: int
    started: float  # camera monotonic timestamps
    last_motion: float
    photos: int = 0
    last_photo: float = -math.inf


class CaptureService(FrameSink, Service):
    name = "capture"

    def __init__(
        self,
        store: CaptureStore,
        detector: MotionDetector,
        settings: CaptureSettings,
        *,
        events: EventLog | None = None,
        on_saved: Callable[[Capture], None] | None = None,
        now: Callable[[], dt.datetime] = dt.datetime.now,
        wall_time: Callable[[], float] = time.time,
    ) -> None:
        if settings.analysis_fps <= 0:
            raise ValueError("capture.analysis_fps must be > 0")
        self.store = store
        self._detector = detector
        self._settings = settings
        self._hours = parse_active_hours(settings.active_hours)
        self._events = events
        self._on_saved = on_saved
        self.tagger: Any = None  # TaggingService, set by Application; only for stats()
        self._now = now
        self._wall_time = wall_time
        self._latest: CameraFrame | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._event: _Event | None = None
        self.paused = False
        self.active = False  # inside active hours and not paused
        self.last_result: MotionResult | None = None
        self.photos_saved = 0
        self.events_seen = 0
        self.errors = 0

    # ---- Service ---------------------------------------------------------------------------

    async def start(self) -> None:
        await asyncio.to_thread(self.store.open)
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="capture", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, 5.0)
            self._thread = None
        if self._event is not None:
            self._end_event()
        await asyncio.to_thread(self.store.close)

    # ---- FrameSink (camera thread) ---------------------------------------------------------

    def offer(self, frame: CameraFrame) -> None:
        self._latest = frame

    # ---- worker thread ---------------------------------------------------------------------

    def _loop(self) -> None:
        interval = 1.0 / self._settings.analysis_fps
        last_seq = -1
        while not self._stop.wait(interval):
            frame = self._latest
            if frame is None or frame.seq == last_seq:
                continue
            last_seq = frame.seq
            try:
                self.process(frame)
            except Exception:
                self.errors += 1
                log.exception("motion capture failed")
                self._stop.wait(1.0)

    def process(self, frame: CameraFrame) -> None:
        """Analyse one frame (public for tests; normally called by the worker thread)."""
        if self.paused or not in_hours(self._hours, self._now().time()):
            if self.active:
                self.active = False
                if self._event is not None:
                    self._end_event()
                self._detector.reset()
            return
        self.active = True
        width, height = frame.lores_size
        y, _, _ = yuv420_planes(frame.lores, width, height)
        result = self._detector.update(y)
        self.last_result = result
        t = frame.timestamp
        event = self._event
        if result.motion:
            if event is None:
                event = self._event = _Event(self.store.next_event_id(), t, t)
                self.events_seen += 1
                log.debug("motion event %d started (score %.3f)", event.id, result.score)
            event.last_motion = t
            s = self._settings
            if event.photos < s.max_per_event and t - event.last_photo >= s.capture_interval_s:
                self._save(frame, result, event)
        elif event is not None and t - event.last_motion > self._settings.quiet_s:
            self._end_event()

    def _save(self, frame: CameraFrame, result: MotionResult, event: _Event) -> None:
        photo = encode_main(frame, self._settings.photo_quality)
        thumb = encode_lores(frame, THUMB_QUALITY)
        height, width = frame.main.shape[:2]
        capture = self.store.add(
            photo,
            thumb,
            ts=self._wall_time(),
            event_id=event.id,
            score=result.score,
            bbox=result.bbox,
            width=width,
            height=height,
        )
        event.photos += 1
        event.last_photo = frame.timestamp
        self.photos_saved += 1
        if self._on_saved is not None:
            self._on_saved(capture)

    def _end_event(self) -> None:
        event, self._event = self._event, None
        if event is None:
            return
        duration = event.last_motion - event.started
        log.debug("motion event %d ended", event.id)
        if event.photos and self._events is not None:
            self._events.info(
                "capture",
                f"motion event {event.id}: {event.photos} photo(s) in {duration:.0f} s",
            )

    # ---- control and inspection ------------------------------------------------------------

    def set_paused(self, paused: bool) -> None:
        self.paused = paused

    def stats(self) -> dict[str, Any]:
        result = self.last_result
        return {
            "enabled": True,
            "paused": self.paused,
            "active": self.active,
            "active_hours": self._settings.active_hours or "always",
            "recording": self._event is not None,
            "last_score": None if result is None else round(result.score, 4),
            "photos_saved": self.photos_saved,
            "events_seen": self.events_seen,
            "errors": self.errors,
            "store": self.store.stats(),
            "detector": self.tagger.stats() if self.tagger is not None else {"enabled": False},
        }
