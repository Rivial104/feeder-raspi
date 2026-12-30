"""Motion captures: list, photo and thumbnail files, pause and resume."""

from __future__ import annotations

import asyncio
import csv
import io
import os
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import numpy as np
import simplejpeg
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field, field_validator
from starlette.background import BackgroundTask

from feeder.vision.capture import CaptureService
from feeder.vision.detector import ANIMAL_LABELS
from feeder.vision.species import SPECIES, is_known
from feeder.vision.store import CaptureStore
from feeder.vision.visit_stats import visit_stats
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
    species: Annotated[str | None, Query(pattern=r"^[a-z_]{1,60}$")] = None,
) -> dict[str, Any]:
    captures = _service(request)
    if species is not None:
        if not is_known(species):
            raise HTTPException(422, "unknown species")
        items = captures.store.recent(limit, before, species=species)
    elif filter == "all":
        items = captures.store.recent(limit, before)
    elif filter == "unlabeled":
        items = captures.store.recent(limit, before, unlabeled=True)
    elif filter == "best":
        items = captures.store.recent(limit, before, favorite=True)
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
        "species": species,
        "detector": captures.stats().get("detector", {"enabled": False}),
    }


class LabelIn(BaseModel):
    box: list[float] = Field(min_length=4, max_length=4)
    species: str

    @field_validator("species")
    @classmethod
    def _species(cls, value: str) -> str:
        if not is_known(value):
            raise ValueError("unknown species")
        return value

    @field_validator("box")
    @classmethod
    def _box(cls, box: list[float]) -> list[float]:
        if not all(0.0 <= v <= 1.0 for v in box):
            raise ValueError("box values must be between 0 and 1")
        if box[2] <= box[0] or box[3] <= box[1]:
            raise ValueError("box needs x1 > x0 and y1 > y0")
        return box


class LabelsIn(BaseModel):
    labels: list[LabelIn] = Field(max_length=100)


class FavoriteIn(BaseModel):
    favorite: bool


@router.put("/api/captures/{capture_id}/favorite")
async def put_favorite(request: Request, capture_id: int, body: FavoriteIn) -> dict[str, Any]:
    store = _service(request).store
    if not store.set_favorite(capture_id, body.favorite):
        raise HTTPException(404, "no such capture")
    capture = store.get(capture_id)
    if capture is None:  # deleted by retention in between
        raise HTTPException(404, "no such capture")
    return capture.to_dict()


@router.get("/api/species")
async def list_species() -> dict[str, Any]:
    return {"species": [s.to_dict() for s in SPECIES]}


@router.put("/api/captures/{capture_id}/labels")
async def put_labels(request: Request, capture_id: int, body: LabelsIn) -> dict[str, Any]:
    store = _service(request).store
    if store.get(capture_id) is None:
        raise HTTPException(404, "no such capture")
    store.set_labels(capture_id, [lb.model_dump() for lb in body.labels], get_actor(request))
    names = ", ".join(lb.species for lb in body.labels) or "none"
    get_context(request).events.info("labels", f"capture {capture_id}: {names}", get_actor(request))
    capture = store.get(capture_id)
    if capture is None:  # deleted by retention in between
        raise HTTPException(404, "no such capture")
    return capture.to_dict()


@router.get("/api/labels")
async def label_summary(request: Request) -> dict[str, Any]:
    return _service(request).store.label_summary()


MARGIN = 0.15


def _build_dataset(store: CaptureStore, target: Path) -> int:
    """Write the training ZIP to target; return the number of crops."""
    rows: list[list[str]] = []
    counters: dict[int, int] = {}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_STORED) as zf:
        pairs = store.dataset_rows()
        cache_id, image = None, None
        for cap, label in pairs:
            path = store.file_path(cap)
            if cache_id != cap.id:
                cache_id, image = cap.id, None
                try:
                    image = simplejpeg.decode_jpeg(path.read_bytes(), colorspace="BGR")
                except (OSError, ValueError):
                    image = None
            if image is None:
                continue
            h, w = image.shape[:2]
            x0, y0, x1, y1 = label.box
            mx, my = (x1 - x0) * MARGIN, (y1 - y0) * MARGIN
            left, right = max(0, int((x0 - mx) * w)), min(w, int(np.ceil((x1 + mx) * w)))
            top, bottom = max(0, int((y0 - my) * h)), min(h, int(np.ceil((y1 + my) * h)))
            if right <= left or bottom <= top:
                continue
            crop = np.ascontiguousarray(image[top:bottom, left:right])
            data = simplejpeg.encode_jpeg(crop, quality=92, colorspace="BGR")
            counters[cap.id] = counters.get(cap.id, 0) + 1
            name = f"{label.species}/{cap.id}-{counters[cap.id]}.jpg"
            zf.writestr(name, data)
            rows.append(
                [
                    name,
                    label.species,
                    str(cap.id),
                    datetime.fromtimestamp(cap.ts).astimezone().isoformat(timespec="seconds"),
                    *(f"{v:.4f}" for v in label.box),
                    label.author or "",
                ]
            )
        if rows:
            with zf.open("labels.csv", "w") as raw:
                text = io.TextIOWrapper(raw, encoding="utf-8", newline="")
                writer = csv.writer(text)
                writer.writerow(
                    ["file", "species", "capture_id", "time", "x0", "y0", "x1", "y1", "author"]
                )
                writer.writerows(rows)
                text.flush()
                text.detach()
    return len(rows)


@router.get("/api/dataset.zip", response_model=None)
async def dataset(request: Request) -> FileResponse | JSONResponse:
    store = _service(request).store
    if not store.label_summary()["per_species"]:
        return JSONResponse({"detail": "no labels yet"}, status_code=404)
    fd, tmp = tempfile.mkstemp(prefix="feeder-dataset-", suffix=".zip")
    os.close(fd)
    target = Path(tmp)
    try:
        count = await asyncio.to_thread(_build_dataset, store, target)
    except BaseException:
        await asyncio.to_thread(target.unlink, missing_ok=True)
        raise
    if count == 0:
        await asyncio.to_thread(target.unlink, missing_ok=True)
        return JSONResponse({"detail": "no labels yet"}, status_code=404)
    return FileResponse(
        target,
        media_type="application/zip",
        filename=f"feeder-dataset-{datetime.now():%Y%m%d}.zip",
        background=BackgroundTask(target.unlink, missing_ok=True),
    )


@router.get("/api/stats")
async def get_visit_stats(
    request: Request,
    days: Annotated[int, Query(ge=1, le=90)] = 14,
    label: Annotated[str, Query(pattern=r"^[a-z ]{1,40}$")] = "bird",
) -> dict[str, Any]:
    ctx = get_context(request)
    captures = _service(request)
    labels = sorted(ANIMAL_LABELS) if label == "animals" else [label]
    return visit_stats(
        captures.store, days, labels, label=label, feed_times=ctx.service.config.feed_times
    )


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
