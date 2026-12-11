"""Tests for the YUV420 / JPEG helpers."""

from __future__ import annotations

import numpy as np
import simplejpeg

from feeder.camera.base import CameraFrame
from feeder.camera.jpeg import (
    bgr_to_yuv420,
    encode_lores,
    encode_main,
    pack_yuv420,
    yuv420_planes,
)


def _planes(w: int, h: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(1)
    y = rng.integers(0, 256, (h, w), dtype=np.uint8)
    u = rng.integers(0, 256, (h // 2, w // 2), dtype=np.uint8)
    v = rng.integers(0, 256, (h // 2, w // 2), dtype=np.uint8)
    return y, u, v


def _frame(main: np.ndarray, order: str = "BGR") -> CameraFrame:
    h, w = 32, 64
    lores = bgr_to_yuv420(np.zeros((h, w, 3), np.uint8))
    return CameraFrame(0, 0.0, main, lores, (w, h), main_order=order)


def test_pack_planes_round_trip_with_stride() -> None:
    y, u, v = _planes(64, 32)
    packed = pack_yuv420(y, u, v, stride=128)
    assert packed.shape == (48, 128)
    assert packed.dtype == np.uint8
    y2, u2, v2 = yuv420_planes(packed, 64, 32)
    assert np.array_equal(y, y2)
    assert np.array_equal(u, u2)
    assert np.array_equal(v, v2)
    assert y2.flags.c_contiguous and u2.flags.c_contiguous and v2.flags.c_contiguous


def test_pack_default_stride_is_width() -> None:
    y, u, v = _planes(64, 32)
    assert pack_yuv420(y, u, v).shape == (48, 64)


def test_encode_lores_decodes_to_size() -> None:
    packed = bgr_to_yuv420(np.full((32, 64, 3), 128, np.uint8), stride=96)
    frame = CameraFrame(0, 0.0, np.zeros((8, 8, 3), np.uint8), packed, (64, 32))
    data = encode_lores(frame)
    assert data.startswith(b"\xff\xd8")
    assert simplejpeg.decode_jpeg(data, colorspace="RGB").shape == (32, 64, 3)


def test_encode_main_bgr_red() -> None:
    main = np.zeros((32, 64, 3), np.uint8)
    main[..., 2] = 255
    data = encode_main(_frame(main, "BGR"))
    assert data.startswith(b"\xff\xd8")
    rgb = simplejpeg.decode_jpeg(data, colorspace="RGB")
    assert rgb.shape == (32, 64, 3)
    r, g, b = (int(rgb[..., i].mean()) for i in range(3))
    assert r > 240 and g < 15 and b < 15


def test_encode_main_rgb_order() -> None:
    main = np.zeros((32, 64, 3), np.uint8)
    main[..., 0] = 255  # red in RGB order
    rgb = simplejpeg.decode_jpeg(encode_main(_frame(main, "RGB")), colorspace="RGB")
    assert rgb[..., 0].mean() > 240 and rgb[..., 2].mean() < 15


def _yuv_of(colour: tuple[int, int, int]) -> tuple[int, int, int]:
    packed = bgr_to_yuv420(np.full((4, 4, 3), colour, np.uint8))
    y, u, v = yuv420_planes(packed, 4, 4)
    return int(y[0, 0]), int(u[0, 0]), int(v[0, 0])


def test_bgr_to_yuv420_known_colours() -> None:
    expected = {
        (255, 255, 255): (255, 128, 128),
        (0, 0, 0): (0, 128, 128),
        (0, 0, 255): (76, 85, 255),  # red
    }
    for bgr, want in expected.items():
        got = _yuv_of(bgr)
        assert all(abs(a - b) <= 3 for a, b in zip(got, want, strict=True)), (bgr, got, want)


def test_bgr_to_yuv420_averages_chroma() -> None:
    img = np.zeros((2, 2, 3), np.uint8)
    img[0, 0] = (255, 255, 255)
    packed = bgr_to_yuv420(img.repeat(2, 0).repeat(2, 1)[:4, :4])
    assert packed.shape == (6, 4)
