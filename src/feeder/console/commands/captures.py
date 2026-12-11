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
BIRDS_DEFAULT = 5
BIRDS_MAX = 50
MB = 1024 * 1024
GB = 1024 * MB


def _size(value: int) -> str:
    return f"{value / GB:.1f} GB" if value >= GB else f"{value / MB:.1f} MB"


def _when(iso: str | None) -> str:
    if not iso:
        return "-"
    return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M:%S")


def _birds_count(args: Sequence[str]) -> int:
    if len(args) == 1:
        return BIRDS_DEFAULT
    if not args[1].isdigit() or not 1 <= int(args[1]) <= BIRDS_MAX:
        raise UsageError(f"N must be a number from 1 to {BIRDS_MAX}")
    return int(args[1])


def _row(label: str, value: object) -> str:
    return f"{label:<20}{value}"


class CapturesCommand(ConsoleCommand):
    name = "captures"
    aliases = ("cap",)
    summary = "motion photos: status, birds, pause, resume"
    usage = "captures [pause|resume|birds [N]]"
    help = (
        "Show the state of motion-triggered photos and the latest ones.\n"
        "`captures birds [N]` lists the newest photos with birds (default 5, max 50).\n"
        "`captures pause` stops taking photos, `captures resume` starts again."
    )
    subcommands = ("pause", "resume", "birds")

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        """Show the status, or pause/resume taking photos."""
        if not args:
            count = 0
        elif args[0] == "birds" and len(args) <= 2:
            count = _birds_count(args)
        elif args[0] in ("pause", "resume") and len(args) == 1:
            count = 0
        else:
            raise UsageError("expected nothing, pause, resume or birds [N]")
        out = ConsoleOutput()
        service = ctx.captures
        if service is None:
            return out.info("captures are disabled")
        if args and args[0] == "birds":
            return self._birds(service, out, count)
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
        self._detector(stats.get("detector") or {}, store, out)
        recent = service.store.recent(RECENT)
        if recent:
            out.info("latest:")
            for c in recent:
                time = datetime.fromtimestamp(c.ts).strftime("%H:%M:%S")
                out.info(f"  {time}  event {c.event_id}  score {c.score:.3f}  {c.width}x{c.height}")
        return out

    def _detector(self, det: dict[str, Any], store: dict[str, Any], out: ConsoleOutput) -> None:
        if not det.get("enabled"):
            out.info(_row("detector", "disabled"))
        elif det.get("error"):
            out.warn(_row("detector", f"error: {det['error']}"))
        elif not det.get("ready"):
            out.info(_row("detector", "loading"))
        else:
            out.info(
                _row(
                    "detector",
                    f"ready, {det.get('tagged', 0)} tagged, {det.get('avg_ms', 0)} ms avg, "
                    f"queue {det.get('queue', 0)}",
                )
            )
        labels: dict[str, int] = store.get("labels") or {}
        if labels:
            ranked = sorted(labels.items(), key=lambda kv: (-kv[1], kv[0]))
            out.info(_row("seen", " · ".join(f"{name} {n}" for name, n in ranked)))

    def _birds(self, service: Any, out: ConsoleOutput, count: int) -> ConsoleOutput:
        found = service.store.recent(count, label="bird")
        if not found:
            return out.info("no bird photos yet")
        for c in found:
            time = datetime.fromtimestamp(c.ts).strftime("%H:%M:%S")
            birds = sorted((d for d in c.detections if d.label == "bird"), key=lambda d: -d.score)
            extra = f"  (+{len(birds) - 1} more)" if len(birds) > 1 else ""
            out.info(f"{time}  event {c.event_id}  bird {birds[0].score:.0%}{extra}")
        return out
