"""Tests for FakeCamera."""

from __future__ import annotations

import time

import numpy as np
import pytest

from feeder.camera.base import CameraError
from feeder.camera.fake_camera import FakeCamera

SMALL = {"main_size": (128, 72), "lores_size": (64, 36)}


class FakeTime:
    """Fake clock whose sleep advances time and records requests."""

    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def test_open_info() -> None:
    info = FakeCamera(**SMALL, fps=10).open()
    assert info.backend == "fake"
    assert info.model == "test pattern"
    assert info.main_size == (128, 72)
    assert info.lores_size == (64, 36)
    assert info.fps == 10


def test_frame_shapes_and_seq() -> None:
    ft = FakeTime()
    cam = FakeCamera(**SMALL, clock=ft.clock, sleep=ft.sleep)
    cam.open()
    frames = [cam.capture() for _ in range(3)]
    assert [f.seq for f in frames] == [0, 1, 2]
    f = frames[0]
    assert f.main.shape == (72, 128, 3) and f.main.dtype == np.uint8
    assert f.lores.shape == (36 * 3 // 2, 64) and f.lores.dtype == np.uint8
    assert f.lores_size == (64, 36)
    assert f.main_order == "BGR"
    assert f.timestamp == pytest.approx(frames[0].timestamp)


def test_pacing_sleeps_one_period() -> None:
    ft = FakeTime()
    cam = FakeCamera(**SMALL, fps=10, clock=ft.clock, sleep=ft.sleep)
    cam.open()
    frames = [cam.capture() for _ in range(4)]
    assert ft.sleeps == pytest.approx([0.1] * 3)
    stamps = [f.timestamp for f in frames]
    assert np.diff(stamps) == pytest.approx([0.1] * 3)


def test_late_consumer_does_not_burst() -> None:
    ft = FakeTime()
    cam = FakeCamera(**SMALL, fps=10, clock=ft.clock, sleep=ft.sleep)
    cam.open()
    cam.capture()
    ft.now += 1.0  # consumer stalled for 10 periods
    cam.capture()
    cam.capture()
    assert ft.sleeps == pytest.approx([0.1])  # only the frame after the late one waits


def test_square_moves_and_frames_differ() -> None:
    ft = FakeTime()
    cam = FakeCamera(**SMALL, fps=2, clock=ft.clock, sleep=ft.sleep)
    cam.open()
    a, b = cam.capture(), cam.capture()
    assert not np.array_equal(a.main, b.main)
    assert not np.array_equal(a.lores, b.lores)


def test_fail_open_counts_across_calls() -> None:
    cam = FakeCamera(**SMALL, fail_open=2)
    for _ in range(2):
        with pytest.raises(CameraError):
            cam.open()
    cam.open()
    cam.capture()


def test_fail_after_resets_on_reopen() -> None:
    cam = FakeCamera(**SMALL, fps=1000, fail_after=2)
    cam.open()
    cam.capture()
    cam.capture()
    with pytest.raises(CameraError):
        cam.capture()
    cam.close()
    cam.close()
    cam.open()
    cam.capture()


def test_capture_before_open_raises() -> None:
    with pytest.raises(CameraError):
        FakeCamera(**SMALL).capture()


def test_full_size_capture_is_cheap() -> None:
    cam = FakeCamera(fps=100000)
    cam.open()
    cam.capture()
    start = time.perf_counter()
    for _ in range(5):
        frame = cam.capture()
    per_frame = (time.perf_counter() - start) / 5
    assert frame.main.shape == (720, 1280, 3)
    assert per_frame < 0.05
