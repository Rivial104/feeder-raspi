"""Tests for MjpegPreview: lazy encoding, viewers, rate cap, snapshots."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import time
from collections.abc import AsyncIterator, Callable

import pytest
import simplejpeg

from feeder.camera.base import CameraFrame
from feeder.camera.fake_camera import FakeCamera
from feeder.camera.hub import FrameHub
from feeder.camera.preview import MjpegPreview

MAIN = (64, 36)
LORES = (32, 20)


def make_frame() -> CameraFrame:
    camera = FakeCamera(main_size=MAIN, lores_size=LORES, fps=1000.0)
    camera.open()
    return camera.capture()


async def wait_for(cond: Callable[[], bool], limit: float = 2.0) -> bool:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.005)
    return cond()


@pytest.fixture
async def preview() -> AsyncIterator[MjpegPreview]:
    preview = MjpegPreview(fps=100.0)
    await preview.start()
    yield preview
    await preview.stop()


async def feed(preview: MjpegPreview, seconds: float, frame: CameraFrame | None = None) -> int:
    """Offer frames with new sequence numbers as fast as practical; returns how many."""
    base = frame or make_frame()
    end = time.monotonic() + seconds
    seq = 0
    while time.monotonic() < end:
        seq += 1
        preview.offer(dataclasses.replace(base, seq=seq))
        await asyncio.sleep(0.001)
    return seq


async def test_no_encoding_without_viewers(preview: MjpegPreview) -> None:
    await feed(preview, 0.3)
    assert preview.encoded == 0
    assert preview.stats()["preview_frames"] == 0


async def test_subscriber_gets_valid_jpeg(preview: MjpegPreview) -> None:
    async with contextlib.aclosing(preview.subscribe()) as frames:
        feeder = asyncio.create_task(feed(preview, 1.0))
        jpeg = await asyncio.wait_for(anext(frames), 2.0)
        feeder.cancel()
    assert jpeg.startswith(b"\xff\xd8")
    decoded = simplejpeg.decode_jpeg(jpeg)
    assert decoded.shape[:2] == (LORES[1], LORES[0])


async def test_two_subscribers_both_receive(preview: MjpegPreview) -> None:
    async def take(count: int) -> list[bytes]:
        async with contextlib.aclosing(preview.subscribe()) as frames:
            return [await anext(frames) for _ in range(count)]

    feeder = asyncio.create_task(feed(preview, 1.5))
    try:
        a, b = await asyncio.wait_for(asyncio.gather(take(2), take(2)), 3.0)
    finally:
        feeder.cancel()
    assert len(a) == len(b) == 2
    assert all(j.startswith(b"\xff\xd8") for j in a + b)


async def test_viewer_count_follows_consumers(preview: MjpegPreview) -> None:
    assert preview.viewers == 0
    first = preview.subscribe()
    second = preview.subscribe()
    feeder = asyncio.create_task(feed(preview, 2.0))
    try:
        await asyncio.wait_for(anext(first), 2.0)
        await asyncio.wait_for(anext(second), 2.0)
        assert preview.viewers == 2
        await first.aclose()
        assert preview.viewers == 1
        await second.aclose()
        assert preview.viewers == 0
    finally:
        feeder.cancel()


async def test_encoding_pauses_after_last_viewer_leaves(preview: MjpegPreview) -> None:
    feeder = asyncio.create_task(feed(preview, 3.0))
    try:
        async with contextlib.aclosing(preview.subscribe()) as frames:
            await asyncio.wait_for(anext(frames), 2.0)
        await asyncio.sleep(0.1)  # let a running encode finish
        count = preview.encoded
        await asyncio.sleep(0.3)
        assert preview.encoded == count
    finally:
        feeder.cancel()


async def test_encoding_rate_is_capped() -> None:
    preview = MjpegPreview(fps=20.0)
    await preview.start()
    try:
        feeder = asyncio.create_task(feed(preview, 0.5))
        async with contextlib.aclosing(preview.subscribe()) as frames:
            reader = asyncio.create_task(_drain(frames))
            await feeder
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        assert 1 <= preview.encoded <= 12
    finally:
        await preview.stop()


async def _drain(frames: AsyncIterator[bytes]) -> None:
    async for _ in frames:
        pass


async def test_works_as_hub_sink(preview: MjpegPreview) -> None:
    hub = FrameHub()
    hub.add_sink(preview)
    base = make_frame()
    async with contextlib.aclosing(preview.subscribe()) as frames:
        task = asyncio.create_task(anext(frames))
        for seq in range(1, 200):
            hub.publish(dataclasses.replace(base, seq=seq))
            await asyncio.sleep(0.005)
            if task.done():
                break
        jpeg = await asyncio.wait_for(task, 1.0)
    assert jpeg.startswith(b"\xff\xd8")


async def test_snapshot_none_before_first_frame(preview: MjpegPreview) -> None:
    assert await preview.snapshot() is None


async def test_snapshot_is_full_resolution(preview: MjpegPreview) -> None:
    preview.offer(make_frame())
    jpeg = await preview.snapshot()
    assert jpeg is not None and jpeg.startswith(b"\xff\xd8")
    assert simplejpeg.decode_jpeg(jpeg).shape[:2] == (MAIN[1], MAIN[0])
    assert preview.encoded == 0  # snapshots do not touch the preview encoder


async def test_stop_releases_waiting_subscriber() -> None:
    preview = MjpegPreview(fps=50.0)
    await preview.start()

    async def consume() -> int:
        return len([jpeg async for jpeg in preview.subscribe()])

    task = asyncio.create_task(consume())  # no frames offered: it waits
    assert await wait_for(lambda: preview.viewers == 1)
    await preview.stop()
    assert await asyncio.wait_for(task, 2.0) == 0
    assert preview.viewers == 0
