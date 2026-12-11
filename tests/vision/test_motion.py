"""Tests for the luma motion detector."""

from __future__ import annotations

import time

import numpy as np
import pytest

from feeder.vision.motion import MotionDetector

H, W = 360, 640


def scene(rng: np.random.Generator, square: tuple[int, int] | None = None, base: int = 100):
    """Noisy grey frame, optionally with a bright 40x40 square at (x, y)."""
    f = base + rng.integers(-3, 4, size=(H, W))
    if square is not None:
        x, y = square
        f[y : y + 40, x : x + 40] = 220
    return np.clip(f, 0, 255).astype(np.uint8)


def warm(det: MotionDetector, rng: np.random.Generator, n: int = 5) -> None:
    for _ in range(n):
        det.update(scene(rng))


def test_static_scene_never_triggers() -> None:
    rng = np.random.default_rng(1)
    det = MotionDetector()
    for _ in range(100):
        r = det.update(scene(rng))
        assert not r.motion and not r.lighting_change
        assert r.bbox is None


def test_square_triggers_after_confirm_frames_with_bbox() -> None:
    rng = np.random.default_rng(2)
    det = MotionDetector(confirm_frames=2)
    warm(det, rng)
    r1 = det.update(scene(rng, (200, 100)))
    assert not r1.motion and r1.score > 0
    r2 = det.update(scene(rng, (200, 100)))
    assert r2.motion
    x0, y0, x1, y1 = r2.bbox
    cx, cy = 4 / W, 4 / H  # one downscaled cell
    assert x0 == pytest.approx(200 / W, abs=cx)
    assert x1 == pytest.approx(240 / W, abs=cx)
    assert y0 == pytest.approx(100 / H, abs=cy)
    assert y1 == pytest.approx(140 / H, abs=cy)


def test_single_frame_flash_does_not_trigger() -> None:
    rng = np.random.default_rng(3)
    det = MotionDetector(confirm_frames=2)
    warm(det, rng)
    assert not det.update(scene(rng, (100, 100))).motion
    assert not det.update(scene(rng)).motion


def test_moving_square_keeps_motion() -> None:
    rng = np.random.default_rng(4)
    det = MotionDetector()
    warm(det, rng)
    results = [det.update(scene(rng, (20 + 15 * i, 100))) for i in range(15)]
    assert all(r.motion for r in results[1:])


def test_lighting_change() -> None:
    rng = np.random.default_rng(5)
    det = MotionDetector()
    warm(det, rng)
    r = det.update(scene(rng, base=160))
    assert r.lighting_change and not r.motion
    r = det.update(scene(rng, base=160))
    assert not r.lighting_change and not r.motion and r.score == 0.0


def test_static_square_is_absorbed() -> None:
    # Changed pixels adapt at alpha/10 = 0.005 per frame; a ~120 delta must fall below the
    # threshold 25: 120 * 0.995**n < 25 -> n ~ 313 frames.
    rng = np.random.default_rng(6)
    det = MotionDetector()
    warm(det, rng)
    stopped_at = None
    seen = False
    for i in range(500):
        motion = det.update(scene(rng, (200, 100))).motion
        seen = seen or motion
        if seen and not motion:
            stopped_at = i
            break
    assert stopped_at is not None
    assert 200 < stopped_at < 450


def test_reset_reinitialises() -> None:
    rng = np.random.default_rng(7)
    det = MotionDetector()
    warm(det, rng)
    det.reset()
    r = det.update(scene(rng, (200, 100)))
    assert not r.motion and r.score == 0.0 and r.bbox is None


def test_shape_change_reinitialises() -> None:
    rng = np.random.default_rng(8)
    det = MotionDetector()
    warm(det, rng)
    r = det.update(np.full((180, 320), 200, dtype=np.uint8))
    assert not r.motion and r.score == 0.0 and not r.lighting_change


def test_full_frame_bbox() -> None:
    det = MotionDetector(max_area=1.0)
    det.update(np.zeros((40, 40), dtype=np.uint8))
    r = det.update(np.full((40, 40), 255, dtype=np.uint8))
    assert r.bbox == (0.0, 0.0, 1.0, 1.0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"downscale": 0},
        {"pixel_threshold": 0},
        {"pixel_threshold": 300},
        {"min_area": 0.0},
        {"max_area": 1.5},
        {"min_area": 0.5, "max_area": 0.5},
        {"alpha": 0.0},
        {"alpha": 1.5},
        {"confirm_frames": 0},
    ],
)
def test_constructor_validation(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        MotionDetector(**kwargs)


def test_performance() -> None:
    rng = np.random.default_rng(9)
    frames = [scene(rng, (100 + i, 100)) for i in range(10)]
    det = MotionDetector()
    t0 = time.perf_counter()
    for i in range(100):
        det.update(frames[i % 10])
    elapsed = time.perf_counter() - t0
    print(f"{elapsed * 10:.3f} ms/update")
    assert elapsed < 0.5
