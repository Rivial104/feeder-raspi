"""Camera endpoints: /stream.mjpg (live preview) and /snapshot.jpg (full resolution)."""

from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from feeder.web.server import get_context

router = APIRouter()

BOUNDARY = "frame"
NO_CACHE = {"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"}


@router.get("/stream.mjpg")
async def stream(request: Request) -> StreamingResponse:
    preview = get_context(request).preview
    if preview is None:
        raise HTTPException(503, "camera is disabled")

    async def parts() -> AsyncIterator[bytes]:
        async for jpeg in preview.subscribe():
            yield (
                (
                    f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\n"
                    f"Content-Length: {len(jpeg)}\r\n\r\n"
                ).encode()
                + jpeg
                + b"\r\n"
            )

    return StreamingResponse(
        parts(),
        media_type=f"multipart/x-mixed-replace; boundary={BOUNDARY}",
        headers=NO_CACHE,
    )


@router.get("/snapshot.jpg")
async def snapshot(request: Request) -> Response:
    preview = get_context(request).preview
    if preview is None:
        raise HTTPException(503, "camera is disabled")
    jpeg = await preview.snapshot()
    if jpeg is None:
        raise HTTPException(503, "no camera frame yet")
    return Response(jpeg, media_type="image/jpeg", headers=NO_CACHE)
