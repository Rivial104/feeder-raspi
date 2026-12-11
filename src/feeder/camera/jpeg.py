"""JPEG helpers for Picamera2-style frames (packed YUV420 lores, BGR/RGB main)."""

from __future__ import annotations

import numpy as np
import simplejpeg

from feeder.camera.base import CameraFrame


def yuv420_planes(
    lores: np.ndarray, width: int, height: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Split a packed YUV420 buffer into C-contiguous Y, U, V planes, dropping stride padding."""
    stride = lores.shape[1]
    quarter = height // 4
    y = lores[:height, :width]
    u = lores[height : height + quarter].reshape(height // 2, stride // 2)[:, : width // 2]
    v = lores[height + quarter : height + 2 * quarter].reshape(height // 2, stride // 2)[
        :, : width // 2
    ]
    # simplejpeg requires C-contiguous planes; this is a no-op copy-wise when stride == width.
    return np.ascontiguousarray(y), np.ascontiguousarray(u), np.ascontiguousarray(v)


def pack_yuv420(
    y: np.ndarray, u: np.ndarray, v: np.ndarray, stride: int | None = None
) -> np.ndarray:
    """Inverse of :func:`yuv420_planes`; pads rows with zeros up to ``stride``."""
    height, width = y.shape
    stride = width if stride is None else stride
    if stride < width or stride % 2 or width % 2 or height % 4:
        raise ValueError("need even width <= stride and height divisible by 4")
    out = np.zeros((height * 3 // 2, stride), dtype=np.uint8)
    out[:height, :width] = y
    quarter = height // 4
    for index, plane in enumerate((u, v)):
        padded = np.zeros((height // 2, stride // 2), dtype=np.uint8)
        padded[:, : width // 2] = plane
        start = height + index * quarter
        out[start : start + quarter] = padded.reshape(quarter, stride)
    return out


def encode_lores(frame: CameraFrame, quality: int = 75) -> bytes:
    """JPEG of the lores (YUV420) stream."""
    width, height = frame.lores_size
    y, u, v = yuv420_planes(frame.lores, width, height)
    return simplejpeg.encode_jpeg_yuv_planes(y, u, v, quality=quality)


def encode_main(frame: CameraFrame, quality: int = 85) -> bytes:
    """JPEG of the main stream, honouring the frame's byte order."""
    return simplejpeg.encode_jpeg(
        np.ascontiguousarray(frame.main),
        quality=quality,
        colorspace=frame.main_order,
        colorsubsampling="420",
    )


def bgr_to_yuv420(image: np.ndarray, stride: int | None = None) -> np.ndarray:
    """BT.601 full-range BGR (H, W, 3) -> packed YUV420 (chroma by 2x2 averaging)."""
    height, width = image.shape[:2]
    b, g, r = (image[..., i].astype(np.float32) for i in range(3))
    y = 0.299 * r + 0.587 * g + 0.114 * b
    u = 128.0 - 0.168736 * r - 0.331264 * g + 0.5 * b
    v = 128.0 + 0.5 * r - 0.418688 * g - 0.081312 * b

    def down(plane: np.ndarray) -> np.ndarray:
        return plane.reshape(height // 2, 2, width // 2, 2).mean(axis=(1, 3))

    def to_u8(plane: np.ndarray) -> np.ndarray:
        return np.clip(np.rint(plane), 0, 255).astype(np.uint8)

    return pack_yuv420(to_u8(y), to_u8(down(u)), to_u8(down(v)), stride)
