"""Camera abstractions: frames, the camera interface and frame consumers (sinks)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np


@dataclass(frozen=True)
class CameraFrame:
    """One capture with both streams of the same sensor readout.

    main:  (H, W, 3) uint8, byte order given by ``main_order`` ("BGR" for Picamera2 RGB888,
           which stores pixels as B, G, R).
    lores: YUV420 planar as (h * 3 // 2, stride) uint8: Y rows, then U, then V.
    """

    seq: int
    timestamp: float  # time.monotonic() at capture
    main: np.ndarray
    lores: np.ndarray
    lores_size: tuple[int, int]  # (width, height); stride may be wider than width
    main_order: str = "BGR"


@dataclass(frozen=True)
class CameraInfo:
    backend: str
    main_size: tuple[int, int]
    lores_size: tuple[int, int]
    fps: float  # requested frame rate
    model: str = ""


class CameraError(RuntimeError):
    """The camera cannot be opened or stopped delivering frames."""


class Camera(ABC):
    """A blocking camera. All methods are called from the capture thread."""

    @abstractmethod
    def open(self) -> CameraInfo:
        """Configure and start streaming. Raises CameraError."""

    @abstractmethod
    def capture(self) -> CameraFrame:
        """Block until the next frame. Raises CameraError."""

    @abstractmethod
    def close(self) -> None:
        """Stop streaming and release the device. Must not raise."""


class FrameSink(ABC):
    """A frame consumer. offer() runs on the capture thread and must never block:
    keep a reference to the newest frame and do the work in your own thread."""

    name: str = "sink"

    @abstractmethod
    def offer(self, frame: CameraFrame) -> None: ...
