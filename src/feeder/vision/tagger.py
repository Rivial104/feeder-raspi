"""TaggingService: runs the object detector on saved captures and stores what it found.

Captures are tagged in a background thread, newest first: every photo the CaptureService
saves is submitted at once, and untagged ones from before (e.g. taken before the model was
installed) are picked up at start. The detector is loaded in that thread, so a slow or
missing model never delays the rest of the application.

With ``keep_only_animals`` a photo in which the detector finds no animal (bird, cat, ...) is
deleted right after tagging: motion alone (leaves in the wind, rain, shadows) is not worth a
photo. Until the detector is ready nothing is deleted; labelled and favourite photos are kept.
"""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

import simplejpeg

from feeder.core.eventlog import EventLog
from feeder.core.lifecycle import Service
from feeder.vision.detector import ANIMAL_LABELS, Detection, Detector, DetectorError
from feeder.vision.store import Capture, CaptureStore

log = logging.getLogger(__name__)

QUEUE_SIZE = 500
MODEL_SIDE = 640  # the detector's input; decoding larger is wasted work


def decode_for_detection(data: bytes) -> object:
    """Decode a JPEG already scaled down by libjpeg-turbo (DCT scaling in steps of 1/8), keeping
    the longer side at least MODEL_SIDE. Faster than a full decode and a smoother downscale
    than resizing afterwards. Boxes are normalised, so the scale does not matter."""
    height, width, _, _ = simplejpeg.decode_jpeg_header(data)
    if width >= height:
        min_w, min_h = MODEL_SIDE, MODEL_SIDE * height // width
    else:
        min_w, min_h = MODEL_SIDE * width // height, MODEL_SIDE
    return simplejpeg.decode_jpeg(data, colorspace="BGR", min_width=min_w, min_height=min_h)


class TaggingService(Service):
    name = "tagger"

    def __init__(
        self,
        store: CaptureStore,
        detector_factory: Callable[[], Detector],
        *,
        events: EventLog | None = None,
        backlog: int = 200,
        keep_only_animals: bool = False,
    ) -> None:
        self._store = store
        self._factory = detector_factory
        self._events = events
        self._backlog = backlog
        self.keep_only_animals = keep_only_animals
        self._queue: queue.Queue[int | None] = queue.Queue(QUEUE_SIZE)
        self._thread: threading.Thread | None = None
        self._announced: deque[int] = deque(maxlen=200)  # event ids already logged
        self._detector: Detector | None = None
        self.detector_name: str | None = None
        self.ready = False
        self.error: str | None = None
        self.tagged = 0
        self.failures = 0
        self.discarded = 0
        self.avg_ms = 0.0

    # ---- Service ---------------------------------------------------------------------------

    async def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="tagger", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        if self._thread is None:
            return
        self._put(None)
        await asyncio.to_thread(self._thread.join, 10.0)
        self._thread = None

    # ---- producer side (capture thread) ----------------------------------------------------

    def submit(self, capture: Capture) -> None:
        if not self._put(capture.id):
            log.debug("tagging queue full: capture %d tagged at next start", capture.id)

    def _put(self, item: int | None) -> bool:
        try:
            self._queue.put_nowait(item)
            return True
        except queue.Full:
            return False

    # ---- worker thread ---------------------------------------------------------------------

    def _run(self) -> None:
        try:
            detector = self._factory()
        except DetectorError as exc:
            self.error = str(exc)
            log.warning("detector disabled: %s", exc)
            return
        except Exception as exc:
            self.error = str(exc)
            log.exception("detector failed to load")
            return
        self._detector = detector
        self.detector_name = detector.name
        self.ready = True
        log.info("detector ready: %s", detector.name)
        try:
            backlog = self._store.pending_analysis(self._backlog)
        except Exception:
            log.exception("cannot list untagged captures")
            backlog = []
        if backlog:
            log.info("tagging %d earlier capture(s)", len(backlog))
        pending = [c.id for c in backlog]
        while True:
            try:
                item = self._queue.get(timeout=0.5) if not pending else self._queue.get_nowait()
            except queue.Empty:
                if not pending:
                    continue
                item = pending.pop(0)
            if item is None:
                return
            self._tag(detector, item)

    def _tag(self, detector: Detector, capture_id: int) -> None:
        capture = self._store.get(capture_id)
        if capture is None or capture.analyzed:
            return
        started = time.monotonic()
        try:
            data = self._store.file_path(capture).read_bytes()
        except FileNotFoundError:
            self._store.set_detections(capture_id, [])  # deleted by retention or by hand
            return
        try:
            image = decode_for_detection(data)
            detections = detector.detect(image, "BGR")
            self._store.set_detections(capture_id, detections)
        except Exception:
            self.failures += 1
            log.exception("tagging capture %d failed", capture_id)
            return
        took = (time.monotonic() - started) * 1000
        self.avg_ms = took if self.tagged == 0 else 0.9 * self.avg_ms + 0.1 * took
        self.tagged += 1
        animals = [d for d in detections if d.label in ANIMAL_LABELS]
        precious = bool(capture.labels) or capture.favorite
        if not animals and self.keep_only_animals and not precious:
            if self._store.delete(capture_id):
                self.discarded += 1
                log.debug("capture %d discarded: no animal", capture_id)
            return
        if animals and capture.event_id not in self._announced:
            self._announced.append(capture.event_id)
            best = max(animals, key=lambda d: d.score)
            if self._events is not None:
                self._events.info(
                    "detector",
                    f"motion event {capture.event_id}: {best.label} ({best.score:.0%})",
                )

    def analyze(self, capture_id: int, confidence: float) -> list[Detection]:
        """Run the detector on a stored photo with a custom threshold, without storing anything.
        For diagnosis (`captures detect`); call it from a worker thread, it takes ~0.1-0.3 s."""
        detector = self._detector
        if detector is None:
            raise RuntimeError(f"detector not ready: {self.error or 'still loading'}")
        capture = self._store.get(capture_id)
        if capture is None:
            raise LookupError(f"no capture with id {capture_id}")
        data = self._store.file_path(capture).read_bytes()
        return detector.detect(decode_for_detection(data), "BGR", confidence=confidence)

    def stats(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "detector": self.detector_name,
            "ready": self.ready,
            "error": self.error,
            "tagged": self.tagged,
            "failures": self.failures,
            "keep_only_animals": self.keep_only_animals,
            "discarded": self.discarded,
            "queue": self._queue.qsize(),
            "avg_ms": round(self.avg_ms, 1),
        }
