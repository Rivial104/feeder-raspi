"""Motion captures: list, photo and thumbnail files, pause and resume."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from feeder.vision.capture import CaptureService
from feeder.vision.detector import ANIMAL_LABELS
from feeder.web.server import get_actor, get_context

router = APIRouter()

# A capture never changes once written, so browsers may keep it forever.
IMAGE_HEADERS = {"Cache-Control": "private, max-age=31536000, immutable"}


def _service(request: Request) -> CaptureService:
    captures = get_context(request).captures
    if captures is None:
        raise HTTPException(503, "captures are disabled")
    return captures


def _image(request: Request, raw_id: str, *, thumb: bool) -> FileResponse:
    captures = _service(request)
    capture = captures.store.get(int(raw_id)) if raw_id.isdigit() and len(raw_id) < 19 else None
    if capture is None:
        raise HTTPException(404, "no such capture")
    path = captures.store.file_path(capture, thumb=thumb)  # from the index, never the URL
    if not path.is_file():
        raise HTTPException(404, "capture file is missing")
    return FileResponse(path, media_type="image/jpeg", headers=IMAGE_HEADERS)


@router.get("/api/captures")
async def list_captures(
    request: Request,
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
    before: Annotated[int | None, Query(ge=1)] = None,
    filter: Annotated[str, Query(pattern=r"^[a-z ]{1,40}$")] = "all",  # noqa: A002
) -> dict[str, Any]:
    captures = _service(request)
    if filter == "all":
        items = captures.store.recent(limit, before)
    elif filter == "animals":
        items = captures.store.recent(limit, before, labels=sorted(ANIMAL_LABELS))
    else:
        label = "bird" if filter == "birds" else filter
        items = captures.store.recent(limit, before, label=label)
    return {
        "captures": [c.to_dict() for c in items],
        "stats": captures.store.stats(),
        "paused": captures.paused,
        "filter": filter,
        "detector": captures.stats().get("detector", {"enabled": False}),
    }


@router.get("/captures/{name}.jpg")
async def photo(request: Request, name: str) -> FileResponse:
    return _image(request, name, thumb=False)


@router.get("/captures/{name}/thumb.jpg")
async def thumbnail(request: Request, name: str) -> FileResponse:
    return _image(request, name, thumb=True)


def _set_paused(request: Request, paused: bool) -> dict[str, bool]:
    captures = _service(request)
    captures.set_paused(paused)
    get_context(request).events.info(
        "capture", "capture paused" if paused else "capture resumed", get_actor(request)
    )
    return {"paused": captures.paused}


@router.post("/api/captures/pause")
async def pause(request: Request) -> dict[str, bool]:
    return _set_paused(request, True)


@router.post("/api/captures/resume")
async def resume(request: Request) -> dict[str, bool]:
    return _set_paused(request, False)
