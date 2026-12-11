"""CaptureService: motion events -> photos (synthetic frames with controlled time)."""

import asyncio
import datetime as dt

import numpy as np
import pytest
import simplejpeg

from feeder.camera.base import CameraFrame
from feeder.camera.fake_camera import FakeCamera
from feeder.camera.hub import FrameHub
from feeder.camera.jpeg import pack_yuv420
from feeder.camera.service import CameraService
from feeder.core.eventlog import EventLog
from feeder.settings import CaptureSettings
from feeder.vision.capture import CaptureService, in_hours, parse_active_hours
from feeder.vision.motion import MotionDetector
from feeder.vision.store import CaptureStore

LW, LH = 320, 180  # lores
MW, MH = 640, 360  # main
T = dt.time


def frame(seq, t, square_x=None):
    y = np.full((LH, LW), 60, np.uint8)
    if square_x is not None:
        y[60:100, square_x : square_x + 40] = 220
    u = np.full((LH // 2, LW // 2), 128, np.uint8)
    lores = pack_yuv420(y, u, u.copy())
    main = np.zeros((MH, MW, 3), np.uint8)
    main[..., 2] = 200
    return CameraFrame(seq, t, main, lores, (LW, LH), "BGR")


class Clock:
    def __init__(self, now=dt.datetime(2026, 5, 4, 12, 0)):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def rig(tmp_path):
    store = CaptureStore(tmp_path / "captures", max_bytes=50 * 1024**2)
    store.open()
    events = EventLog()
    clock = Clock()
    settings = CaptureSettings(
        capture_interval_s=2.0, max_per_event=3, quiet_s=3.0, active_hours="06:00-20:00"
    )
    service = CaptureService(
        store, MotionDetector(confirm_frames=1), settings, events=events, now=clock
    )
    yield service, store, events, clock
    store.close()


def test_parse_active_hours():
    assert parse_active_hours("06:00-20:00") == (T(6), T(20))
    assert parse_active_hours("  ") is None
    assert parse_active_hours("22:00 - 04:30") == (T(22), T(4, 30))
    for bad in ("6-20", "06:00", "06:00-06:00", "x-y"):
        with pytest.raises(ValueError):
            parse_active_hours(bad)


def test_in_hours_wraps_midnight():
    day, night = (T(6), T(20)), (T(22), T(4))
    assert in_hours(day, T(12)) and not in_hours(day, T(20)) and in_hours(day, T(6))
    assert in_hours(night, T(23)) and in_hours(night, T(1)) and not in_hours(night, T(12))
    assert in_hours(None, T(3))


def test_event_photos_interval_limit_and_end(rig):
    service, store, events, _ = rig
    service.process(frame(0, 0.0))  # background
    assert service.photos_saved == 0
    service.process(frame(1, 0.2, square_x=100))  # motion: first photo at once
    assert service.photos_saved == 1
    service.process(frame(2, 0.4, square_x=140))  # within capture_interval
    assert service.photos_saved == 1
    for i, t in enumerate((2.3, 4.4, 6.5, 8.6)):  # 2 more allowed (max_per_event=3)
        service.process(frame(3 + i, t, square_x=100 + 40 * (i % 2)))
    assert service.photos_saved == 3
    assert service.stats()["recording"] is True
    service.process(frame(10, 10.0))  # calm, but quiet_s not over yet
    assert service.stats()["recording"] is True
    service.process(frame(11, 12.0))
    assert service.stats()["recording"] is False
    captures = store.recent()
    assert len(captures) == 3 and {c.event_id for c in captures} == {1}
    assert any("motion event 1: 3 photo(s)" in e.message for e in events.recent())


def test_photos_are_jpegs_of_both_streams(rig):
    service, store, _, _ = rig
    service.process(frame(0, 0.0))
    service.process(frame(1, 0.2, square_x=100))
    capture = store.recent()[0]
    photo = store.file_path(capture).read_bytes()
    thumb = store.file_path(capture, thumb=True).read_bytes()
    assert simplejpeg.decode_jpeg(photo).shape[:2] == (MH, MW)
    assert simplejpeg.decode_jpeg(thumb).shape[:2] == (LH, LW)
    assert capture.width == MW and capture.height == MH
    assert capture.bbox is not None and capture.score > 0


def test_second_event_gets_new_id(rig):
    service, store, _, _ = rig
    service.process(frame(0, 0.0))
    service.process(frame(1, 0.2, square_x=100))
    service.process(frame(2, 5.0))  # calm > quiet_s: event 1 over
    service.process(frame(3, 5.2, square_x=200))
    assert sorted({c.event_id for c in store.recent()}) == [1, 2]


def test_outside_active_hours_nothing_happens(rig):
    service, store, _, clock = rig
    clock.now = dt.datetime(2026, 5, 4, 23, 0)
    service.process(frame(0, 0.0))
    service.process(frame(1, 0.2, square_x=100))
    assert store.recent() == []
    assert service.active is False


def test_leaving_active_hours_ends_the_event(rig):
    service, _, events, clock = rig
    service.process(frame(0, 0.0))
    service.process(frame(1, 0.2, square_x=100))
    clock.now = dt.datetime(2026, 5, 4, 20, 0)
    service.process(frame(2, 0.4, square_x=140))
    assert service.stats()["recording"] is False
    assert any("motion event 1" in e.message for e in events.recent())


def test_paused(rig):
    service, store, _, _ = rig
    service.set_paused(True)
    service.process(frame(0, 0.0))
    service.process(frame(1, 0.2, square_x=100))
    assert store.recent() == []
    assert service.stats()["paused"] is True


def test_stats_keys(rig):
    stats = rig[0].stats()
    assert {"enabled", "paused", "active", "recording", "photos_saved", "store"} <= stats.keys()


def test_invalid_settings(tmp_path):
    store = CaptureStore(tmp_path, max_bytes=1024)
    with pytest.raises(ValueError):
        CaptureService(store, MotionDetector(), CaptureSettings(analysis_fps=0))
    with pytest.raises(ValueError):
        CaptureService(store, MotionDetector(), CaptureSettings(active_hours="soon"))


async def test_with_fake_camera_end_to_end(tmp_path):
    store = CaptureStore(tmp_path / "captures", max_bytes=50 * 1024**2)
    settings = CaptureSettings(
        active_hours="", analysis_fps=30, capture_interval_s=0.1, max_per_event=5
    )
    capture = CaptureService(store, MotionDetector(), settings)
    hub = FrameHub()
    hub.add_sink(capture)
    camera = CameraService(FakeCamera((640, 360), (320, 180), fps=60), hub)
    await capture.start()
    await camera.start()
    try:
        for _ in range(60):  # the fake camera's moving square is "motion"
            if capture.photos_saved >= 2:
                break
            await asyncio.sleep(0.05)
        assert capture.photos_saved >= 2
        assert all(store.file_path(c).exists() for c in store.recent())
    finally:
        await camera.stop()
        await capture.stop()
    assert capture.errors == 0


def test_default_is_always_active_also_at_night(tmp_path):
    store = CaptureStore(tmp_path / "captures", max_bytes=50 * 1024**2)
    store.open()
    try:
        night = Clock(dt.datetime(2026, 5, 4, 2, 30))
        service = CaptureService(
            store, MotionDetector(confirm_frames=1), CaptureSettings(), now=night
        )
        service.process(frame(0, 0.0))
        service.process(frame(1, 0.2, square_x=100))
        assert service.photos_saved == 1
        assert service.stats()["active_hours"] == "always"
    finally:
        store.close()
