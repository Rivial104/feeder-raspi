"""TaggingService: tags saved captures in a background thread."""

import asyncio

import numpy as np
import pytest
import simplejpeg

from feeder.camera.fake_camera import FakeCamera
from feeder.core.eventlog import EventLog
from feeder.vision.detector import Detection, Detector, DetectorError, FakeDetector
from feeder.vision.store import CaptureStore
from feeder.vision.tagger import TaggingService


def jpeg_of(image):
    return simplejpeg.encode_jpeg(image, 85, colorspace="BGR")


def square_photo():
    camera = FakeCamera((640, 360), (320, 180), fps=1000)
    camera.open()
    return camera.capture().main


def grey_photo():
    return np.full((360, 640, 3), 90, np.uint8)


def add(store, image, event_id=1):
    return store.add(
        jpeg_of(image),
        b"thumb",
        ts=1.0e9,
        event_id=event_id,
        score=0.1,
        bbox=None,
        width=image.shape[1],
        height=image.shape[0],
    )


async def wait_for(predicate, seconds=3.0):
    for _ in range(int(seconds / 0.02)):
        if predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not reached")


async def run_tagger(store, factory, events=None, backlog=200):
    tagger = TaggingService(store, factory, events=events, backlog=backlog)
    await tagger.start()
    return tagger


async def test_submitted_capture_is_tagged_and_logged(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=10**8)
    store.open()
    events = EventLog()
    tagger = await run_tagger(store, FakeDetector, events)
    try:
        bird = add(store, square_photo(), event_id=7)
        empty = add(store, grey_photo(), event_id=8)
        tagger.submit(bird)
        tagger.submit(empty)
        await wait_for(lambda: tagger.tagged == 2)
        assert store.get(bird.id).detected == ["bird"]
        assert store.get(empty.id).analyzed and store.get(empty.id).detections == ()
        assert [e.message for e in events.recent()] == ["motion event 7: bird (90%)"]
        assert tagger.stats()["ready"] is True
    finally:
        await tagger.stop()
        store.close()


async def test_announces_each_event_once(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=10**8)
    store.open()
    events = EventLog()
    tagger = await run_tagger(store, FakeDetector, events)
    try:
        for _ in range(3):
            tagger.submit(add(store, square_photo(), event_id=3))
        await wait_for(lambda: tagger.tagged == 3)
        assert len(events.recent()) == 1
    finally:
        await tagger.stop()
        store.close()


async def test_backlog_is_tagged_at_start(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=10**8)
    store.open()
    earlier = [add(store, square_photo()) for _ in range(3)]
    tagger = await run_tagger(store, FakeDetector, backlog=2)
    try:
        await wait_for(lambda: tagger.tagged == 2)
        await asyncio.sleep(0.1)
        analyzed = [store.get(c.id).analyzed for c in earlier]
        assert analyzed == [False, True, True]  # newest first, limited to the backlog
    finally:
        await tagger.stop()
        store.close()


async def test_missing_model_disables_tagging_without_crashing(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=10**8)
    store.open()

    def broken():
        raise DetectorError("model not found")

    tagger = await run_tagger(store, broken)
    try:
        await wait_for(lambda: tagger.error is not None)
        tagger.submit(add(store, square_photo()))  # must not raise
        assert tagger.stats()["ready"] is False
        assert "model not found" in tagger.stats()["error"]
    finally:
        await tagger.stop()
        store.close()


async def test_deleted_file_is_marked_analyzed(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=10**8)
    store.open()
    capture = add(store, square_photo())
    store.file_path(capture).unlink()
    tagger = await run_tagger(store, FakeDetector, backlog=0)
    try:
        tagger.submit(capture)
        await wait_for(lambda: store.get(capture.id).analyzed)
    finally:
        await tagger.stop()
        store.close()


class Exploding(Detector):
    name = "exploding"

    def detect(self, image, order="BGR"):
        raise RuntimeError("boom")


async def test_detector_errors_are_counted(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=10**8)
    store.open()
    tagger = await run_tagger(store, Exploding, backlog=0)
    try:
        tagger.submit(add(store, square_photo()))
        await wait_for(lambda: tagger.failures == 1)
        assert tagger.stats()["failures"] == 1
    finally:
        await tagger.stop()
        store.close()


def test_detection_type_is_compatible_with_store():
    # the store accepts the detector's Detection objects as they are
    d = Detection("bird", 14, 0.8, (0.1, 0.2, 0.3, 0.4))
    assert d.to_dict()["label"] == "bird"


def test_decode_for_detection_scales_down_but_keeps_model_size():
    from feeder.vision.tagger import decode_for_detection

    image = np.zeros((1080, 1920, 3), np.uint8)
    small = decode_for_detection(jpeg_of(image))
    assert small.shape == (405, 720, 3)  # 3/8: the smallest M/8 scale with width >= 640
    tiny = decode_for_detection(jpeg_of(np.zeros((360, 640, 3), np.uint8)))
    assert tiny.shape == (360, 640, 3)  # never upscaled, never below the model size


class Recording(Detector):
    name = "recording"

    def __init__(self):
        self.calls = []

    def detect(self, image, order="BGR", confidence=None):
        self.calls.append(confidence)
        return [Detection("book", 73, 0.6, (0.1, 0.1, 0.9, 0.9))]


async def test_analyze_uses_custom_threshold_and_stores_nothing(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=10**8)
    store.open()
    recording = Recording()
    tagger = await run_tagger(store, lambda: recording, backlog=0)
    try:
        await wait_for(lambda: tagger.ready)
        capture = add(store, square_photo())
        found = await asyncio.to_thread(tagger.analyze, capture.id, 0.05)
        assert [d.label for d in found] == ["book"]
        assert recording.calls == [0.05]
        assert store.get(capture.id).analyzed is False
        with pytest.raises(LookupError):
            tagger.analyze(999, 0.1)
    finally:
        await tagger.stop()
        store.close()


async def test_analyze_before_ready_raises(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=10**8)
    tagger = TaggingService(store, FakeDetector)  # not started
    with pytest.raises(RuntimeError):
        tagger.analyze(1, 0.1)


async def test_keep_only_animals_deletes_photos_without_animals(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=10**8)
    store.open()
    tagger = TaggingService(store, FakeDetector, backlog=0, keep_only_animals=True)
    await tagger.start()
    try:
        bird = add(store, square_photo(), event_id=1)
        empty = add(store, grey_photo(), event_id=2)
        empty_file = store.file_path(empty)
        tagger.submit(bird)
        tagger.submit(empty)
        await wait_for(lambda: tagger.tagged == 2)
        assert store.get(bird.id).detected == ["bird"]
        assert store.get(empty.id) is None
        assert not empty_file.exists()
        assert tagger.stats()["discarded"] == 1
    finally:
        await tagger.stop()
        store.close()


async def test_keep_only_animals_keeps_labelled_photo(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=10**8)
    store.open()
    empty = add(store, grey_photo())
    store.set_labels(empty.id, [{"species": "parus_major", "box": [0.1, 0.1, 0.3, 0.3]}], None)
    tagger = TaggingService(store, FakeDetector, backlog=0, keep_only_animals=True)
    await tagger.start()
    try:
        tagger.submit(empty)
        await wait_for(lambda: tagger.tagged == 1)
        assert store.get(empty.id) is not None
        assert tagger.discarded == 0
    finally:
        await tagger.stop()
        store.close()


async def test_keep_only_animals_keeps_favorite_photo(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=10**8)
    store.open()
    empty = add(store, grey_photo())
    store.set_favorite(empty.id, True)
    tagger = TaggingService(store, FakeDetector, backlog=0, keep_only_animals=True)
    await tagger.start()
    try:
        tagger.submit(empty)
        await wait_for(lambda: tagger.tagged == 1)
        assert store.get(empty.id) is not None
        assert tagger.discarded == 0
    finally:
        await tagger.stop()
        store.close()
