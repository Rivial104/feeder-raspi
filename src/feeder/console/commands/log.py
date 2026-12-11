"""`log`: the most recent events."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from feeder.console.base import CommandContext, ConsoleCommand, ConsoleOutput, Level, UsageError
from feeder.core.eventlog import LEVELS

DEFAULT_COUNT = 20


class LogCommand(ConsoleCommand):
    name = "log"
    summary = "show recent events"
    usage = "log [N] [--level debug|info|warn|error]"
    help = (
        "Show the last N events (default 20), oldest first.\n"
        "--level LEVEL shows only events at or above that level."
    )

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        """Print recent events."""
        count: int | None = None
        level: str | None = None
        items = list(args)
        while items:
            arg = items.pop(0)
            if arg == "--level":
                if not items:
                    raise UsageError("--level needs a value")
                level = items.pop(0).lower()
                if level not in LEVELS:
                    raise UsageError(f"unknown level {level!r}")
            elif arg.startswith("-"):
                raise UsageError(f"unknown option {arg!r}")
            elif count is None:
                if not arg.isdigit() or int(arg) < 1:
                    raise UsageError(f"N must be a positive integer, got {arg!r}")
                count = int(arg)
            else:
                raise UsageError(f"unexpected argument {arg!r}")

        entries = ctx.service.recent_events(count or DEFAULT_COUNT, level)
        out = ConsoleOutput()
        if not entries:
            return out.info("no events")
        for e in entries:
            when = datetime.fromtimestamp(e.ts).strftime("%H:%M:%S")
            text = f"{when} {e.level:<5} {e.source}: {e.message}"
            if e.actor:
                text += f" (by {e.actor})"
            out.add(out_level(e.level), text)
        return out


def out_level(level: str) -> Level:
    """Map a log level to a console level."""
    return Level(level) if level in ("warn", "error") else Level.INFO
