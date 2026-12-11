"""Cheap luma-based motion detector (the MotionGate step of the analysis pipeline)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class MotionResult:
    """Outcome of one detector update."""

    motion: bool
    score: float
    bbox: tuple[float, float, float, float] | None
    lighting_change: bool = False


class MotionDetector:
    """Background-subtraction motion detector working on a downscaled Y plane."""

    def __init__(
        self,
        *,
        downscale: int = 4,
        pixel_threshold: int = 25,
        min_area: float = 0.005,
        max_area: float = 0.6,
        alpha: float = 0.05,
        confirm_frames: int = 2,
    ) -> None:
        if downscale < 1:
            raise ValueError("downscale must be >= 1")
        if not 0 < pixel_threshold <= 255:
            raise ValueError("pixel_threshold must be in (0, 255]")
        if not 0 < min_area < 1:
            raise ValueError("min_area must be in (0, 1)")
        if not 0 < max_area <= 1:
            raise ValueError("max_area must be in (0, 1]")
        if min_area >= max_area:
            raise ValueError("min_area must be < max_area")
        if not 0 < alpha <= 1:
            raise ValueError("alpha must be in (0, 1]")
        if confirm_frames < 1:
            raise ValueError("confirm_frames must be >= 1")
        self._downscale = downscale
        self._threshold = float(pixel_threshold)
        self._min_area = min_area
        self._max_area = max_area
        self._alpha = alpha
        self._confirm = confirm_frames
        self._background: np.ndarray | None = None
        self._streak = 0

    def reset(self) -> None:
        """Forget the background; the next frame re-initialises it."""
        self._background = None
        self._streak = 0

    def _downscaled(self, y: np.ndarray) -> np.ndarray:
        d = self._downscale
        h, w = y.shape
        h2, w2 = h - h % d, w - w % d
        if h2 == 0 or w2 == 0:
            raise ValueError("frame smaller than downscale factor")
        blocks = y[:h2, :w2].reshape(h2 // d, d, w2 // d, d)
        return blocks.mean(axis=(1, 3), dtype=np.float32)

    def update(self, y: np.ndarray) -> MotionResult:
        """Process one (h, w) uint8 luma frame and return the detection result."""
        if y.ndim != 2:
            raise ValueError("expected a 2-D luma plane")
        frame = self._downscaled(y)
        bg = self._background
        if bg is None or bg.shape != frame.shape:
            self._background = frame
            self._streak = 0
            return MotionResult(False, 0.0, None)

        diff = frame - bg
        mask = np.abs(diff) > self._threshold
        score = float(mask.mean())

        if score > self._max_area:
            self._background = frame
            self._streak = 0
            return MotionResult(False, score, None, lighting_change=True)

        # Slow absorption where changed, normal adaptation elsewhere.
        rate = np.where(mask, np.float32(self._alpha * 0.1), np.float32(self._alpha))
        bg += rate * diff

        if score < self._min_area:
            self._streak = 0
            return MotionResult(False, score, None)

        self._streak += 1
        rows = np.flatnonzero(mask.any(axis=1))
        cols = np.flatnonzero(mask.any(axis=0))
        hh, ww = mask.shape
        bbox = (
            float(cols[0]) / ww,
            float(rows[0]) / hh,
            float(cols[-1] + 1) / ww,
            float(rows[-1] + 1) / hh,
        )
        return MotionResult(self._streak >= self._confirm, score, bbox)
