"""REST API: thin handlers over FeederService."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from feeder.domain.config_store import ConfigError, parse_hhmm
from feeder.domain.service import ClockNotSynchronizedError, GuardWindowError
from feeder.link.stm_link import CommandResult, Outcome
from feeder.web.server import get_actor, get_context

router = APIRouter()

_STATUS_BY_OUTCOME = {
    Outcome.ACK: 200,
    Outcome.NACK: 409,
    Outcome.TIMEOUT: 504,
}


class ConfigUpdate(BaseModel):
    """Partial configuration update; at least one field is required."""

    feed_times: list[str] | None = None
    revolution: float | None = None


def _result_response(result: CommandResult) -> JSONResponse:
    return JSONResponse(result.to_dict(), status_code=_STATUS_BY_OUTCOME[result.outcome])


@router.get("/state")
async def get_state(request: Request) -> dict[str, Any]:
    """Full state snapshot."""
    return get_context(request).service.state()


@router.get("/config")
async def get_config(request: Request) -> dict[str, Any]:
    """Current configuration."""
    return get_context(request).service.config.to_dict()


@router.put("/config")
async def put_config(body: ConfigUpdate, request: Request) -> dict[str, Any]:
    """Update feed times and/or revolutions; nothing is applied if anything is invalid."""
    if body.feed_times is None and body.revolution is None:
        raise HTTPException(422, "provide feed_times and/or revolution")
    service = get_context(request).service
    actor = get_actor(request)
    try:
        times = None if body.feed_times is None else tuple(parse_hhmm(t) for t in body.feed_times)
        service.config.replace(feed_times=times, revolution=body.revolution)  # validate only
        warnings: list[str] = []
        if times is not None:
            warnings += service.set_feed_times(times, actor).warnings
        if body.revolution is not None:
            warnings += service.set_revolution(body.revolution, actor).warnings
    except ConfigError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"config": service.config.to_dict(), "warnings": warnings}


@router.post("/actions/spin")
async def spin(request: Request) -> JSONResponse:
    """Dispense one portion now."""
    return _result_response(await get_context(request).service.spin(get_actor(request)))


@router.post("/actions/stop")
async def stop(request: Request) -> JSONResponse:
    """Stop the motor."""
    return _result_response(await get_context(request).service.stop(get_actor(request)))


@router.post("/actions/time-sync")
async def time_sync(request: Request, force: bool = False) -> JSONResponse:
    """Send the Raspberry Pi time to the STM."""
    service = get_context(request).service
    try:
        result = await service.sync_time(get_actor(request), force=force)
    except (GuardWindowError, ClockNotSynchronizedError) as exc:
        return JSONResponse({"detail": str(exc)}, status_code=409)
    return _result_response(result)


@router.get("/events")
async def get_events(
    request: Request,
    limit: int = Query(100, ge=1, le=1000),
    level: Literal["debug", "info", "warn", "error"] = "info",
) -> list[dict[str, Any]]:
    """Recent log entries at or above `level`, oldest first."""
    entries = get_context(request).service.recent_events(limit, level)
    return [e.to_dict() for e in entries]


@router.get("/health")
async def health(request: Request) -> JSONResponse:
    """200 when the STM link is connected, otherwise 503."""
    link = get_context(request).service.state()["link"]
    ok = link["state"] == "connected"
    body = {"status": "ok" if ok else "degraded", "link": link["state"]}
    return JSONResponse(body, status_code=200 if ok else 503)
