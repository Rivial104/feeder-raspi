"""Web server: FastAPI app factory and the uvicorn Service running inside our event loop."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import mimetypes
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.requests import HTTPConnection

from feeder.console.console import Console
from feeder.core.eventlog import EventLog
from feeder.core.events import EventBus
from feeder.core.lifecycle import Service
from feeder.domain.service import FeederService

if TYPE_CHECKING:
    from feeder.camera.preview import MjpegPreview
    from feeder.camera.service import CameraService
    from feeder.vision.capture import CaptureService

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
IDENTITY_HEADER = "Tailscale-User-Login"  # set by `tailscale serve`

# ES modules are refused unless served as JavaScript; some systems map .js differently.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")


class RevalidatedStaticFiles(StaticFiles):
    """Static files the browser must revalidate (ETag), so an update is picked up at once."""

    def file_response(self, *args: Any, **kwargs: Any) -> Any:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


@dataclass(frozen=True)
class WebContext:
    """Everything the HTTP and WebSocket handlers need."""

    service: FeederService
    console: Console
    bus: EventBus
    events: EventLog
    # Only true when the server listens on localhost behind `tailscale serve`:
    # otherwise anyone could send the header.
    trust_identity_headers: bool = True
    camera: CameraService | None = None
    preview: MjpegPreview | None = None
    captures: CaptureService | None = None

    def state(self) -> dict[str, Any]:
        """Feeder state plus camera and capture status: what GET /api/state and WebSocket send."""
        return {
            **self.service.state(),
            "camera": camera_stats(self.camera, self.preview),
            "captures": self.captures.stats() if self.captures else {"enabled": False},
        }


def camera_stats(camera: CameraService | None, preview: MjpegPreview | None) -> dict[str, Any]:
    if camera is None:
        return {"enabled": False}
    stats = {"enabled": True, **camera.stats()}
    if preview is not None:
        stats.update(preview.stats())
    return stats


def get_context(conn: HTTPConnection) -> WebContext:
    return conn.app.state.ctx


def get_actor(conn: HTTPConnection) -> str | None:
    ctx = get_context(conn)
    if ctx.trust_identity_headers:
        login = conn.headers.get(IDENTITY_HEADER)
        if login:
            return login
    return conn.client.host if conn.client else None


def create_app(ctx: WebContext) -> FastAPI:
    from feeder.web import api, captures, stream, ws

    app = FastAPI(
        title="Feeder",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
    )
    app.state.ctx = ctx
    app.include_router(api.router, prefix="/api")
    app.include_router(ws.router)
    app.include_router(stream.router)
    app.include_router(captures.router)
    app.mount("/static", RevalidatedStaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    return app


class _EmbeddedServer(uvicorn.Server):
    """uvicorn without its own signal handling: Application owns SIGINT/SIGTERM."""

    @contextlib.contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


class WebServer(Service):
    name = "web"

    def __init__(self, app: FastAPI, host: str, port: int) -> None:
        self._config = uvicorn.Config(
            app,
            host=host,
            port=port,
            lifespan="off",
            access_log=False,
            log_level="warning",
            timeout_graceful_shutdown=2,
        )
        self._server: _EmbeddedServer | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._server = _EmbeddedServer(self._config)
        self._task = asyncio.create_task(self._serve(), name="web")
        while not self._server.started:
            if self._task.done():
                await self._task  # re-raises the startup error
                raise RuntimeError("web server stopped during startup")
            await asyncio.sleep(0.01)
        log.info("web UI on http://%s:%d", self._config.host, self._config.port)

    async def _serve(self) -> None:
        try:
            await self._server.serve()
        except SystemExit as exc:  # uvicorn exits when it cannot bind
            raise RuntimeError(f"cannot listen on {self._config.host}:{self._config.port}") from exc

    async def stop(self) -> None:
        if self._server is None or self._task is None:
            return
        self._server.should_exit = True
        try:
            await asyncio.wait_for(self._task, timeout=5)
        except (TimeoutError, RuntimeError):
            self._task.cancel()
        self._server = None
        self._task = None
