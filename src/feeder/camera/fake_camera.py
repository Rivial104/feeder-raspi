"""FakeCamera: a synthetic test-pattern camera for development and tests."""

from __future__ import annotations

import time
from collections.abc import Callable

import numpy as np

from feeder.camera.base import Camera, CameraError, CameraFrame, CameraInfo
from feeder.camera.jpeg import bgr_to_yuv420

_BARS_BGR = (
    (192, 192, 192),
    (0, 192, 192),
    (192, 192, 0),
    (0, 192, 0),
    (192, 0, 192),
    (0, 0, 192),
    (192, 0, 0),
)
_SQUARE_BGR = (60, 255, 255)  # bright yellow
_BAR_BGR = (255, 255, 255)
_PERIOD_S = 4.0  # one left-right-left sweep of the square
_COUNTER_STEPS = 32


def _bars(width: int, height: int) -> np.ndarray:
    index = np.arange(width) * len(_BARS_BGR) // width
    row = np.array(_BARS_BGR, dtype=np.uint8)[index]
    return np.ascontiguousarray(np.broadcast_to(row, (height, width, 3)))


def _even(value: float) -> int:
    return int(value) // 2 * 2


class FakeCamera(Camera):
    """Colour bars, a bright square sweeping left-right and a frame-counter bar on top."""

    def __init__(
        self,
        main_size: tuple[int, int] = (1280, 720),
        lores_size: tuple[int, int] = (640, 360),
        fps: float = 15.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        fail_open: int = 0,
        fail_after: int | None = None,
    ) -> None:
        self._main_size = main_size
        self._lores_size = lores_size
        self._fps = fps
        self._clock = clock
        self._sleep = sleep
        self._fail_open = fail_open
        self._fail_after = fail_after
        self._opens = 0
        self._seq = 0
        self._since_open = 0
        self._next_slot: float | None = None
        self._bg_main: np.ndarray | None = None
        self._bg_lores: np.ndarray | None = None

    def open(self) -> CameraInfo:
        self._opens += 1
        if self._opens <= self._fail_open:
            raise CameraError(f"fake camera: simulated open failure {self._opens}")
        mw, mh = self._main_size
        lw, lh = self._lores_size
        self._bg_main = _bars(mw, mh)
        self._bg_lores = bgr_to_yuv420(_bars(lw, lh))
        self._since_open = 0
        self._next_slot = None
        return CameraInfo(
            backend="fake",
            main_size=self._main_size,
            lores_size=self._lores_size,
            fps=self._fps,
            model="test pattern",
        )

    def capture(self) -> CameraFrame:
        if self._bg_main is None or self._bg_lores is None:
            raise CameraError("fake camera is not open")
        if self._fail_after is not None and self._since_open >= self._fail_after:
            raise CameraError("fake camera: simulated failure")
        self._pace()
        stamp = self._clock()
        seq = self._seq
        self._seq += 1
        self._since_open += 1

        phase = (stamp / _PERIOD_S) % 1.0
        pos = 1.0 - abs(2.0 * phase - 1.0)  # triangle wave 0..1
        steps = seq % _COUNTER_STEPS + 1

        main = self._draw_main(pos, steps)
        lores = self._draw_lores(pos, steps)
        return CameraFrame(
            seq=seq,
            timestamp=stamp,
            main=main,
            lores=lores,
            lores_size=self._lores_size,
            main_order="BGR",
        )

    def close(self) -> None:
        """Nothing to release."""

    def _pace(self) -> None:
        period = 1.0 / self._fps
        now = self._clock()
        if self._next_slot is None or now > self._next_slot:
            self._next_slot = now  # late (or first frame): no catch-up burst
        elif now < self._next_slot:
            self._sleep(self._next_slot - now)
        self._next_slot += period

    def _draw_main(self, pos: float, steps: int) -> np.ndarray:
        assert self._bg_main is not None
        w, h = self._main_size
        main = self._bg_main.copy()
        size = h // 5
        x = int(pos * (w - size))
        y = (h - size) // 2
        main[y : y + size, x : x + size] = _SQUARE_BGR
        main[: max(4, h // 90), : w * steps // _COUNTER_STEPS] = _BAR_BGR
        return main

    def _draw_lores(self, pos: float, steps: int) -> np.ndarray:
        assert self._bg_lores is not None
        w, h = self._lores_size
        lores = self._bg_lores.copy()  # stride == width
        planes = (
            lores[:h],
            *(
                lores[h + i * (h // 4) : h + (i + 1) * (h // 4)].reshape(h // 2, w // 2)
                for i in range(2)
            ),
        )
        size = max(2, _even(h // 5))
        x = _even(pos * (w - size))
        y = _even((h - size) // 2)
        bar_h = max(2, _even(h // 90))
        bar_w = _even(w * steps / _COUNTER_STEPS)
        for colour, region in ((_SQUARE_BGR, (y, size, x, size)), (_BAR_BGR, (0, bar_h, 0, bar_w))):
            yy, hh, xx, ww = region
            yv, uv, vv = _yuv_of(colour)
            planes[0][yy : yy + hh, xx : xx + ww] = yv
            planes[1][yy // 2 : (yy + hh) // 2, xx // 2 : (xx + ww) // 2] = uv
            planes[2][yy // 2 : (yy + hh) // 2, xx // 2 : (xx + ww) // 2] = vv
        return lores


def _yuv_of(colour: tuple[int, int, int]) -> tuple[int, int, int]:
    """Y, U, V of one BGR colour (via a tiny 4x4 conversion)."""
    packed = bgr_to_yuv420(np.full((4, 4, 3), colour, dtype=np.uint8))
    return int(packed[0, 0]), int(packed[4, 0]), int(packed[5, 0])
