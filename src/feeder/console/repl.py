"""Development REPL: the web console in a local terminal (python -m feeder --sim --repl)."""

from __future__ import annotations

import asyncio
import contextlib
import sys
import threading
from collections.abc import Callable

from feeder.console.base import ConsoleOutput, Level, Style
from feeder.console.console import Console
from feeder.core.lifecycle import Service

COLORS = {Level.INFO: "", Level.OK: "\033[32m", Level.WARN: "\033[33m", Level.ERROR: "\033[31m"}
RESET = "\033[0m"
CMD_COLOR = "\033[36m"  # cyan
PROMPT = "feeder> "


def render(output: ConsoleOutput, color: bool = True) -> str:
    lines = []
    for line in output.lines:
        if not color:
            lines.append(line.text)
            continue
        prefix = COLORS[line.level]
        if line.spans:
            body = "".join(
                f"{CMD_COLOR}{s.text}{RESET}{prefix}" if s.style is Style.CMD else s.text
                for s in line.spans
            )
        else:
            body = line.text
        lines.append(f"{prefix}{body}{RESET}" if prefix or line.spans else body)
    return "\n".join(lines)


class ReplService(Service):
    """Reads stdin in a daemon thread (blocking input cannot be cancelled) and runs commands."""

    name = "repl"

    def __init__(self, console: Console, on_eof: Callable[[], None]) -> None:
        self._console = console
        self._on_eof = on_eof
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._color = sys.stdout.isatty()

    async def start(self) -> None:
        loop = asyncio.get_running_loop()

        def reader() -> None:
            for line in sys.stdin:
                loop.call_soon_threadsafe(self._queue.put_nowait, line)
            loop.call_soon_threadsafe(self._queue.put_nowait, None)

        threading.Thread(target=reader, name="repl-stdin", daemon=True).start()
        self._task = asyncio.create_task(self._run(), name="repl")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _run(self) -> None:
        print("type `help` for commands, Ctrl+D to quit", flush=True)
        while True:
            print(PROMPT, end="", flush=True)
            line = await self._queue.get()
            if line is None:
                print()
                self._on_eof()
                return
            output = await self._console.execute(line, actor="repl", session="repl")
            if output.clear and self._color:
                print("\033[2J\033[H", end="")
            if output.lines:
                print(render(output, self._color), flush=True)
