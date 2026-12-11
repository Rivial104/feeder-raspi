"""CameraService: runs the capture loop in a thread and reopens the camera after errors.

The camera runs all the time, also with nobody watching: later the image analysis uses the
same frames (docs/architecture.md §4.6).
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

from feeder.camera.base import Camera, CameraError, CameraInfo
from feeder.camera.hub import FrameHub
from feeder.core.lifecycle import Service

log = logging.getLogger(__name__)


class CameraService(Service):
    name = "camera"

    def __init__(
        self, camera: Camera, hub: FrameHub, *, backend: str = "", reopen_delay: float = 5.0
    ) -> None:
        self._camera = camera
        self.hub = hub
        self._backend = backend
        self._reopen_delay = reopen_delay
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.info: CameraInfo | None = None
        self.running = False
        self.errors = 0
        self.last_error: str | None = None

    async def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("camera service already started")
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="camera", daemon=True)
        self._thread.start()

    async def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, 5.0)
            if self._thread.is_alive():
                log.warning("camera thread did not stop in time")
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.info = self._camera.open()
                log.info(
                    "camera started: %s main %dx%d lores %dx%d @ %g fps",
                    self.info.model or self.info.backend,
                    *self.info.main_size,
                    *self.info.lores_size,
                    self.info.fps,
                )
                self.running = True
                self.hub.restart_timing()
                while not self._stop.is_set():
                    self.hub.publish(self._camera.capture())
            except CameraError as exc:
                self._record(exc)
                log.error("camera: %s (reopening in %.0f s)", exc, self._reopen_delay)
            except Exception as exc:  # anything from the driver
                self._record(exc)
                log.exception("camera failed, reopening in %.0f s", self._reopen_delay)
            finally:
                self.running = False
                self._camera.close()
            self._stop.wait(self._reopen_delay)

    def _record(self, exc: Exception) -> None:
        self.errors += 1
        self.last_error = str(exc) or type(exc).__name__

    def stats(self) -> dict[str, Any]:
        info = self.info
        return {
            "backend": self._backend,
            "running": self.running,
            "model": info.model if info else None,
            "main_size": list(info.main_size) if info else None,
            "lores_size": list(info.lores_size) if info else None,
            "requested_fps": info.fps if info else None,
            "errors": self.errors,
            "last_error": self.last_error,
            **self.hub.stats(),
        }
