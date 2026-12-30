"""WebSocket /ws: live state and events to the browser, console commands from it.

Server -> client:
  {"type": "hello",   "state": {...}, "events": [...], "commands": [...]}
  {"type": "state",   "data": {...}}       on STATUS (~1/s), link and config changes
  {"type": "event",   "data": {...}}       every EventLog entry
  {"type": "console", "id": N, "lines": [...], "clear": false}
  {"type": "error",   "message": "..."}
Client -> server:
  {"type": "console", "id": N, "line": "cmd spin"}
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from feeder.core.events import Topic
from feeder.web.server import WebContext, get_actor, get_context

log = logging.getLogger(__name__)
router = APIRouter()

MAX_LINE = 500
HELLO_EVENTS = 100
STATE_TOPICS = {Topic.STATUS.value, Topic.LINK.value, Topic.CONFIG.value}


class ClientSession:
    """One browser connection: a sender (bus -> socket) and a receiver (socket -> console)."""

    def __init__(self, websocket: WebSocket, ctx: WebContext, actor: str | None) -> None:
        self._ws = websocket
        self._ctx = ctx
        self._actor = actor
        self._send_lock = asyncio.Lock()

    async def run(self) -> None:
        sub = self._ctx.bus.subscribe(
            Topic.STATUS, Topic.LINK, Topic.CONFIG, Topic.LOG, maxsize=200
        )
        try:
            await self._send(
                {
                    "type": "hello",
                    "state": self._ctx.state(),
                    "events": [e.to_dict() for e in self._ctx.service.recent_events(HELLO_EVENTS)],
                    "commands": self._ctx.console.completions(),
                }
            )
            tasks = [
                asyncio.create_task(self._pump(sub), name="ws-send"),
                asyncio.create_task(self._receive(), name="ws-receive"),
            ]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    exc = task.exception()
                    if exc is not None and not _is_disconnect(exc):
                        log.warning("websocket session ended: %r", exc)
            finally:
                for task in tasks:
                    task.cancel()
                for task in tasks:
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
        finally:
            sub.close()

    async def _pump(self, sub: Any) -> None:
        async for event in sub:
            if event.topic == Topic.LOG:
                await self._send({"type": "event", "data": event.payload.to_dict()})
            elif event.topic in STATE_TOPICS:
                await self._send({"type": "state", "data": self._ctx.state()})

    async def _receive(self) -> None:
        while True:
            try:
                message = await self._ws.receive_json()
            except WebSocketDisconnect:
                return
            except ValueError:
                await self._send({"type": "error", "message": "invalid JSON"})
                continue
            if not isinstance(message, dict) or message.get("type") != "console":
                await self._send({"type": "error", "message": "unknown message type"})
                continue
            line = message.get("line")
            if not isinstance(line, str) or len(line) > MAX_LINE:
                await self._send({"type": "error", "message": "invalid console line"})
                continue
            output = await self._ctx.console.execute(
                line, actor=self._actor, session=f"ws-{id(self)}"
            )
            await self._send({"type": "console", "id": message.get("id"), **output.to_dict()})

    async def _send(self, message: dict[str, Any]) -> None:
        async with self._send_lock:
            await self._ws.send_json(message)


def _is_disconnect(exc: BaseException) -> bool:
    return isinstance(exc, WebSocketDisconnect | RuntimeError | ConnectionError)


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()
    session = ClientSession(websocket, get_context(websocket), get_actor(websocket))
    await session.run()
