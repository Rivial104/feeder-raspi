"""Tests for CameraService with FakeCamera."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable

from feeder.camera.base import CameraFrame, FrameSink
from feeder.camera.fake_camera import FakeCamera
from feeder.camera.hub import FrameHub
from feeder.camera.service import CameraService

SMALL = {"main_size": (64, 36), "lores_size": (32, 20), "fps": 200.0}


class CollectSink(FrameSink):
    name = "collect"

    def __init__(self, want: int = 5) -> None:
        self.frames: list[CameraFrame] = []
        self.want = want
        self.event = threading.Event()

    def offer(self, frame: CameraFrame) -> None:
        self.frames.append(frame)
        if len(self.frames) >= self.want:
            self.event.set()


class BrokenSink(FrameSink):
    name = "broken"

    def offer(self, frame: CameraFrame) -> None:
        raise RuntimeError("boom")


async def _wait(cond: Callable[[], bool], limit: float = 2.0) -> bool:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.005)
    return cond()


async def test_delivers_frames_to_sink() -> None:
    hub = FrameHub()
    sink = CollectSink()
    hub.add_sink(sink)
    svc = CameraService(FakeCamera(**SMALL), hub, backend="fake", reopen_delay=0.01)
    await svc.start()
    try:
        assert await asyncio.to_thread(sink.event.wait, 2.0)
        assert svc.running
        assert hub.stats()["fps"] > 0
        assert [f.seq for f in sink.frames[:3]] == [0, 1, 2]
    finally:
        await svc.stop()


async def test_recovers_after_failure() -> None:
    hub = FrameHub()
    svc = CameraService(FakeCamera(**SMALL, fail_after=3), hub, reopen_delay=0.01)
    await svc.start()
    try:
        assert await _wait(lambda: svc.errors >= 1 and hub.frames > 6)
        assert svc.last_error
    finally:
        await svc.stop()


async def test_open_failures_then_running() -> None:
    hub = FrameHub()
    svc = CameraService(FakeCamera(**SMALL, fail_open=2), hub, reopen_delay=0.01)
    await svc.start()
    try:
        assert await _wait(lambda: svc.running and hub.frames > 0)
        assert svc.errors == 2
    finally:
        await svc.stop()


async def test_stop_is_quick_and_thread_ends() -> None:
    svc = CameraService(FakeCamera(**SMALL), FrameHub(), reopen_delay=5.0)
    await svc.start()
    thread = svc._thread
    assert thread is not None
    await asyncio.sleep(0.05)
    start = time.monotonic()
    await svc.stop()
    assert time.monotonic() - start < 1.0
    assert not thread.is_alive()


async def test_stop_during_reopen_wait() -> None:
    svc = CameraService(FakeCamera(**SMALL, fail_open=100), FrameHub(), reopen_delay=30.0)
    await svc.start()
    await _wait(lambda: svc.errors >= 1)
    start = time.monotonic()
    await svc.stop()
    assert time.monotonic() - start < 1.0


async def test_failing_sink_does_not_stop_others() -> None:
    hub = FrameHub()
    good = CollectSink()
    hub.add_sink(BrokenSink())
    hub.add_sink(good)
    svc = CameraService(FakeCamera(**SMALL), hub, reopen_delay=0.01)
    await svc.start()
    try:
        assert await asyncio.to_thread(good.event.wait, 2.0)
    finally:
        await svc.stop()


async def test_stats_keys() -> None:
    hub = FrameHub()
    svc = CameraService(FakeCamera(**SMALL), hub, backend="fake", reopen_delay=0.01)
    assert svc.stats()["running"] is False
    await svc.start()
    try:
        assert await _wait(lambda: hub.frames > 0)
        stats = svc.stats()
    finally:
        await svc.stop()
    expected = {
        "backend", "running", "model", "main_size", "lores_size", "requested_fps",
        "errors", "last_error", "frames", "fps", "last_frame_age_s",
    }  # fmt: skip
    assert expected <= set(stats)
    assert stats["backend"] == "fake"
    assert stats["main_size"] == [64, 36]
