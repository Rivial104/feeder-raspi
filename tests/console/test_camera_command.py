"""Tests for the `camera` console command."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import pytest

from feeder.camera.fake_camera import FakeCamera
from feeder.camera.hub import FrameHub
from feeder.camera.preview import MjpegPreview
from feeder.camera.service import CameraService
from feeder.console.base import Level
from feeder.console.commands.camera import CameraCommand
from feeder.console.console import Console

SMALL = {"main_size": (64, 36), "lores_size": (32, 20), "fps": 100.0}


def console_for(rig, camera=None, preview=None) -> Console:
    return Console(rig.service, commands=[CameraCommand()], camera=camera, preview=preview)


async def wait_for(cond: Callable[[], bool], limit: float = 2.0) -> bool:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.005)
    return cond()


def levels(out, text):
    return [line.level for line in out.lines if text in line.text]


async def test_disabled(rig):
    out = await console_for(rig).execute("camera", "t")
    assert out.text == "camera is disabled"
    assert out.lines[0].level is Level.INFO


async def test_alias_is_registered(rig):
    out = await console_for(rig).execute("cam", "t")
    assert out.text == "camera is disabled"


async def test_usage_error_with_args(rig):
    out = await console_for(rig).execute("camera now", "t")
    assert out.lines[0].level is Level.ERROR
    assert "no arguments" in out.text


async def test_shows_stats_of_running_camera(rig):
    hub = FrameHub()
    service = CameraService(FakeCamera(**SMALL), hub, backend="fake", reopen_delay=0.01)
    preview = MjpegPreview()
    hub.add_sink(preview)
    await service.start()
    try:
        assert await wait_for(lambda: hub.frames > 5 and hub.fps > 0)
        out = await console_for(rig, service, preview).execute("camera", "t")
    finally:
        await service.stop()
    text = out.text
    assert "fake (test pattern)" in text
    assert "64x36" in text and "32x20" in text
    assert "requested 100" in text
    assert "viewers" in text and "preview frames" in text
    assert Level.OK in levels(out, "running")
    assert Level.WARN not in [line.level for line in out.lines]


async def test_warns_about_errors(rig):
    hub = FrameHub()
    service = CameraService(FakeCamera(**SMALL, fail_open=1), hub, reopen_delay=0.01)
    await service.start()
    try:
        assert await wait_for(lambda: service.running and hub.frames > 0)
        out = await console_for(rig, service).execute("camera", "t")
    finally:
        await service.stop()
    assert Level.WARN in levels(out, "errors")
    assert "preview frames" not in out.text  # no preview configured


async def test_not_running_is_an_error(rig):
    hub = FrameHub()
    service = CameraService(FakeCamera(**SMALL, fail_open=100), hub, reopen_delay=30.0)
    await service.start()
    try:
        assert await wait_for(lambda: service.errors >= 1)
        out = await console_for(rig, service).execute("camera", "t")
    finally:
        await service.stop()
    assert Level.ERROR in levels(out, "not running")
    assert "simulated open failure" in out.text
    assert "never" in out.text


class StubCamera:
    """Minimal stand-in for CameraService.stats()."""

    def __init__(self, **stats) -> None:
        self._stats = {
            "backend": "fake", "running": True, "model": None, "main_size": [64, 36],
            "lores_size": [32, 20], "requested_fps": 30.0, "errors": 0, "last_error": None,
            "frames": 10, "fps": 30.0, "last_frame_age_s": 0.1,
            **stats,
        }  # fmt: skip

    def stats(self):
        return dict(self._stats)


@pytest.mark.parametrize(
    ("stats", "label"),
    [
        ({"fps": 10.0}, "fps"),
        ({"last_frame_age_s": 3.5}, "last frame"),
        ({"errors": 2}, "errors"),
    ],
)
async def test_warn_thresholds(rig, stats, label):
    out = await console_for(rig, StubCamera(**stats)).execute("camera", "t")
    assert Level.WARN in levels(out, label)


async def test_healthy_stub_has_no_warnings(rig):
    out = await console_for(rig, StubCamera()).execute("camera", "t")
    assert all(line.level is not Level.WARN for line in out.lines)
