"""CSI camera through Picamera2 (Raspberry Pi OS: `sudo apt install python3-picamera2`).

Two streams from one sensor readout, scaled by the ISP:
- main  RGB888 (stored as B, G, R): analysis crops, snapshots,
- lores YUV420: browser preview, motion detection.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

from feeder.camera.base import Camera, CameraError, CameraFrame, CameraInfo

log = logging.getLogger(__name__)

AF_MODE_MANUAL = 0  # libcamera controls.AfModeEnum
AF_MODE_CONTINUOUS = 2
CAPTURE_TIMEOUT_S = 3.0


def quiet_libcamera() -> None:
    """Keep libcamera/Picamera2 start-up chatter out of the logs (errors still show).

    libcamera reads LIBCAMERA_LOG_LEVELS when its camera manager starts, so call this
    before the first Picamera2 use. An explicitly set variable is respected.
    """
    os.environ.setdefault("LIBCAMERA_LOG_LEVELS", "*:ERROR")
    logging.getLogger("picamera2").setLevel(logging.WARNING)


class Picamera2Camera(Camera):
    def __init__(
        self,
        main_size: tuple[int, int] = (1920, 1080),
        lores_size: tuple[int, int] = (640, 360),
        fps: float = 15.0,
        focus: str = "auto",  # "auto" (continuous AF) or a lens position in dioptres, e.g. "2.5"
        camera_index: int = 0,
    ) -> None:
        self._main_size = main_size
        self._lores_size = lores_size
        self._fps = fps
        self._focus = focus
        self._index = camera_index
        self._cam: Any = None
        self._seq = 0
        self._lores_actual = lores_size

    def open(self) -> CameraInfo:
        quiet_libcamera()
        try:
            from picamera2 import Picamera2
        except ImportError as exc:
            raise CameraError(
                "picamera2 is not installed (sudo apt install python3-picamera2; "
                "create the venv with --system-site-packages)"
            ) from exc
        try:
            cam = Picamera2(self._index)
        except (IndexError, RuntimeError) as exc:
            raise CameraError(f"no camera found: {exc}") from exc
        self._cam = cam
        try:
            config = cam.create_video_configuration(
                main={"size": self._main_size, "format": "RGB888"},
                lores={"size": self._lores_size, "format": "YUV420"},
                controls={"FrameRate": float(self._fps)},
                buffer_count=4,
                queue=False,  # capture the next frame, not a buffered older one
            )
            cam.configure(config)
            self._apply_focus(cam)
            cam.start()
            actual = cam.camera_configuration()
            main_size = tuple(actual["main"]["size"])
            self._lores_actual = tuple(actual["lores"]["size"])
            model = cam.camera_properties.get("Model", "")
        except Exception as exc:
            self.close()
            raise CameraError(f"cannot start the camera: {exc}") from exc
        self._seq = 0
        return CameraInfo("picamera2", main_size, self._lores_actual, self._fps, model)

    def _apply_focus(self, cam: Any) -> None:
        if "AfMode" not in cam.camera_controls:
            return  # fixed-focus module
        if self._focus == "auto":
            cam.set_controls({"AfMode": AF_MODE_CONTINUOUS})
            return
        try:
            position = float(self._focus)
        except ValueError:
            log.warning("camera.focus must be 'auto' or a number, got %r", self._focus)
            return
        cam.set_controls({"AfMode": AF_MODE_MANUAL, "LensPosition": position})

    def capture(self) -> CameraFrame:
        cam = self._cam
        if cam is None:
            raise CameraError("camera is not open")
        try:
            request = self._capture_request(cam)
        except TimeoutError as exc:
            raise CameraError(f"no frame for {CAPTURE_TIMEOUT_S:.0f} s") from exc
        timestamp = time.monotonic()
        try:
            main = request.make_array("main")
            lores = request.make_array("lores")
        finally:
            request.release()
        frame = CameraFrame(
            seq=self._seq,
            timestamp=timestamp,
            main=main,
            lores=lores,
            lores_size=self._lores_actual,
            main_order="BGR",
        )
        self._seq += 1
        return frame

    @staticmethod
    def _capture_request(cam: Any) -> Any:
        # Prefer a bounded wait so a stuck camera is noticed and reopened.
        try:
            job = cam.capture_request(wait=False)
            return cam.wait(job, timeout=CAPTURE_TIMEOUT_S)
        except TypeError:  # older Picamera2 without wait(job, timeout)
            return cam.capture_request()

    def close(self) -> None:
        cam, self._cam = self._cam, None
        if cam is None:
            return
        for action in (cam.stop, cam.close):
            try:
                action()
            except Exception as exc:
                log.debug("camera %s failed: %s", action.__name__, exc)
