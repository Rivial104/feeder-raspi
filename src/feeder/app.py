"""Application: the composition root. Builds components and runs their lifecycle."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

from feeder.console.console import Console
from feeder.core.eventlog import EventLog
from feeder.core.events import EventBus
from feeder.core.lifecycle import Service
from feeder.domain.clock import SystemClock
from feeder.domain.config_store import ConfigStore
from feeder.domain.reconciler import Reconciler
from feeder.domain.service import FeederService
from feeder.domain.state import FeederState
from feeder.link.stm_link import StmLink
from feeder.link.transport import Transport
from feeder.settings import Settings

if TYPE_CHECKING:
    from feeder.camera.base import Camera

log = logging.getLogger(__name__)


class Application:
    """Owns every Service; starts them bottom-up and stops them top-down."""

    def __init__(self, settings: Settings, services: list[Service] | None = None) -> None:
        self.settings = settings
        self.bus = EventBus()
        self.event_log = EventLog(self.bus)
        self.link: StmLink | None = None
        self.service: FeederService | None = None
        self.console: Console | None = None
        self.camera: Any = None  # CameraService
        self.preview: Any = None  # MjpegPreview
        self.captures: Any = None  # CaptureService, None when [capture] enabled = false
        self.tagger: Any = None  # TaggingService, None when disabled
        self._log_handler: logging.Handler | None = None
        self._services: list[Service] = services if services is not None else self._build()
        self._started: list[Service] = []
        self._stop_requested = asyncio.Event()

    def _build(self) -> list[Service]:
        # start() goes top to bottom, stop() bottom to top: subscribers start before the
        # link produces the first STATUS; the web server starts last.
        settings = self.settings
        s = settings.serial
        link = StmLink(
            self._build_transport(),
            self.bus,
            reply_timeout=s.reply_timeout_ms / 1000,
            max_attempts=s.max_attempts,
            heartbeat_interval=s.heartbeat_interval_s,
        )
        # In simulation the dev machine clock is trusted without checking NTP.
        clock = SystemClock(require_sync=not settings.simulate)
        store = ConfigStore(settings.storage.data_dir / "config.json", self.bus)
        store.load()
        reconciler = Reconciler(link, store, clock, self.bus)
        state = FeederState(self.bus, link, store, reconciler, clock, self.event_log)
        self.link = link
        self.service = FeederService(link, store, reconciler, state, clock, self.event_log)
        camera, preview = self._build_camera()
        self.camera, self.preview = camera, preview
        capture = self._build_capture(camera.hub)
        self.captures = capture
        self.console = Console(self.service, camera=camera, preview=preview, captures=capture)
        web = self._build_web()
        # the capture service opens the store, so the tagger starts after it and stops before it
        optional = [s for s in (capture, self.tagger) if s is not None]
        from feeder.core.watchdog import LoopWatchdog

        return [LoopWatchdog(), reconciler, state, link, preview, *optional, camera, web]

    def _build_capture(self, hub: Any) -> Any:
        c = self.settings.capture
        if not c.enabled:
            return None
        from feeder.vision.capture import CaptureService
        from feeder.vision.motion import MotionDetector
        from feeder.vision.store import CaptureStore

        root = Path(c.dir)
        if not root.is_absolute():
            root = self.settings.storage.data_dir / root
        store = CaptureStore(root, max_bytes=int(c.max_storage_gb * 1024**3))
        detector = MotionDetector(
            pixel_threshold=c.pixel_threshold,
            min_area=c.min_area,
            max_area=c.max_area,
            confirm_frames=c.confirm_frames,
        )
        tagger = self._build_tagger(store)
        service = CaptureService(
            store,
            detector,
            c,
            events=self.event_log,
            on_saved=tagger.submit if tagger is not None else None,
        )
        service.tagger = tagger
        self.tagger = tagger
        hub.add_sink(service)
        return service

    def _build_tagger(self, store: Any) -> Any:
        d = self.settings.detector
        if not d.enabled:
            return None
        from feeder.vision.tagger import TaggingService

        model = Path(d.model)
        if not model.is_absolute():
            model = self.settings.storage.data_dir / model

        def make_detector() -> Any:
            if d.backend == "fake":
                from feeder.vision.detector import FakeDetector

                return FakeDetector()
            from feeder.vision.detector import OnnxYoloDetector

            return OnnxYoloDetector(model, confidence=d.confidence, threads=d.threads)

        return TaggingService(
            store,
            make_detector,
            events=self.event_log,
            backlog=d.backlog,
            keep_only_animals=d.keep_only_animals,
        )

    def _build_camera(self) -> tuple[Any, Any]:
        from feeder.camera.hub import FrameHub
        from feeder.camera.preview import MjpegPreview
        from feeder.camera.service import CameraService

        c = self.settings.camera
        camera: Camera
        if c.backend == "fake":
            from feeder.camera.fake_camera import FakeCamera

            camera = FakeCamera(c.main_size, c.lores_size, c.fps)
        else:
            from feeder.camera.picamera2_camera import Picamera2Camera

            camera = Picamera2Camera(c.main_size, c.lores_size, c.fps, focus=c.focus)
        hub = FrameHub()
        preview = MjpegPreview(fps=c.preview_fps, quality=c.jpeg_quality)
        hub.add_sink(preview)
        return CameraService(camera, hub, backend=c.backend), preview

    def _build_web(self) -> Service:
        from feeder.web.server import WebContext, WebServer, create_app

        host, port = self.settings.web.host, self.settings.web.port
        ctx = WebContext(
            service=self.service,
            console=self.console,
            bus=self.bus,
            events=self.event_log,
            # Tailscale identity headers can be trusted only behind `tailscale serve`,
            # i.e. when nothing but localhost can reach the server.
            trust_identity_headers=host in ("127.0.0.1", "localhost", "::1"),
            camera=self.camera,
            preview=self.preview,
            captures=self.captures,
        )
        return WebServer(create_app(ctx), host, port)

    def _build_transport(self) -> Transport:
        if self.settings.simulate:
            from feeder.link.sim_transport import SimTransport
            from feeder.sim.stm_simulator import StmSimulator

            return SimTransport(StmSimulator())
        from feeder.link.serial_transport import SerialTransport

        return SerialTransport(self.settings.serial.port, self.settings.serial.baudrate)

    def add_service(self, service: Service) -> None:
        """Append a service (started last, stopped first). Only before run()."""
        self._services.append(service)

    async def start(self) -> None:
        self.bus.bind(asyncio.get_running_loop())
        self._log_handler = self.event_log.logging_handler(logging.INFO)
        logging.getLogger("feeder").addHandler(self._log_handler)
        for service in self._services:
            log.info("starting %s", service.name)
            await service.start()
            self._started.append(service)

    async def stop(self) -> None:
        while self._started:
            service = self._started.pop()
            log.info("stopping %s", service.name)
            try:
                await service.stop()
            except Exception:
                log.exception("error while stopping %s", service.name)
        if self._log_handler is not None:
            logging.getLogger("feeder").removeHandler(self._log_handler)
            self._log_handler = None

    def request_stop(self) -> None:
        self._stop_requested.set()

    async def run(self) -> None:
        """Start everything, wait for request_stop(), then stop everything."""
        try:
            await self.start()
            mode = "simulation" if self.settings.simulate else "hardware"
            log.info("feeder running (%s mode)", mode)
            await self._stop_requested.wait()
        finally:
            await self.stop()
            log.info("feeder stopped")
