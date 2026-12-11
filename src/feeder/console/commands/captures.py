"""`captures`: motion-triggered photos: status, recent photos, pause and resume."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from feeder.console.base import (
    CommandContext,
    ConsoleCommand,
    ConsoleOutput,
    Level,
    UsageError,
    cmd,
)

RECENT = 5
MB = 1024 * 1024
GB = 1024 * MB


def _size(value: int) -> str:
    return f"{value / GB:.1f} GB" if value >= GB else f"{value / MB:.1f} MB"


def _when(iso: str | None) -> str:
    if not iso:
        return "-"
    return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M:%S")


def _row(label: str, value: object) -> str:
    return f"{label:<20}{value}"


class CapturesCommand(ConsoleCommand):
    name = "captures"
    aliases = ("cap",)
    summary = "motion photos: status, pause, resume"
    usage = "captures [pause|resume]"
    help = (
        "Show the state of motion-triggered photos and the latest ones.\n"
        "`captures pause` stops taking photos, `captures resume` starts again."
    )
    subcommands = ("pause", "resume")

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        """Show the status, or pause/resume taking photos."""
        if len(args) > 1 or (args and args[0] not in self.subcommands):
            raise UsageError("expected nothing, pause or resume")
        out = ConsoleOutput()
        service = ctx.captures
        if service is None:
            return out.info("captures are disabled")
        if args:
            paused = args[0] == "pause"
            service.set_paused(paused)
            return out.ok("captures paused" if paused else "captures resumed")
        return self._status(service, out)

    def _status(self, service: Any, out: ConsoleOutput) -> ConsoleOutput:
        stats: dict[str, Any] = service.stats()
        store: dict[str, Any] = stats.get("store") or {}
        paused = bool(stats.get("paused"))
        if paused:
            out.parts(
                Level.WARN,
                _row("enabled", "yes, paused: "),
                cmd("captures resume"),
                " to continue",
            )
        else:
            out.info(_row("enabled", "yes"))
        hours = stats.get("active_hours", "always")
        out.info(_row("active", f"{'yes' if stats.get('active') else 'no'} (hours: {hours})"))
        out.info(_row("recording now", "yes" if stats.get("recording") else "no"))
        score = stats.get("last_score")
        out.info(_row("last motion score", "none yet" if score is None else f"{score:.3f}"))
        out.info(_row("photos saved", stats.get("photos_saved", 0)))
        errors = stats.get("errors", 0)
        (out.warn if errors else out.info)(_row("errors", errors))
        out.info(_row("store", f"{store.get('count', 0)} photos, {store.get('today', 0)} today"))
        out.info(
            _row(
                "store size",
                f"{_size(store.get('bytes', 0))} of {_size(store.get('max_bytes', 0))}",
            )
        )
        out.info(_row("oldest", _when(store.get("oldest"))))
        out.info(_row("newest", _when(store.get("newest"))))
        recent = service.store.recent(RECENT)
        if recent:
            out.info("latest:")
            for c in recent:
                time = datetime.fromtimestamp(c.ts).strftime("%H:%M:%S")
                out.info(f"  {time}  event {c.event_id}  score {c.score:.3f}  {c.width}x{c.height}")
        return out
