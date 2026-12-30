"""`captures`: motion-triggered photos: status, recent photos, pause, resume and cleanup."""

from __future__ import annotations

import asyncio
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


DEL_KINDS = {"untagged": "untagged", "untaged": "untagged", "nonbirds": "nonbirds"}
DEL_WHAT = {
    "untagged": "photos with no detection at all",
    "nonbirds": "photos without a detected bird",
}


def _row(label: str, value: object) -> str:
    return f"{label:<20}{value}"


class CapturesCommand(ConsoleCommand):
    name = "captures"
    aliases = ("cap",)
    summary = "motion photos: status, birds, pause, resume, del"
    usage = "captures [pause|resume|birds [N]|detect ID [MIN]|del untagged|nonbirds]"
    help = (
        "Show the state of motion-triggered photos and the latest ones.\n"
        "`captures birds [N]` lists the newest photos with birds (default 5, max 50).\n"
        "`captures pause` stops taking photos, `captures resume` starts again.\n"
        "`captures detect ID [MIN]` re-runs the detector on photo ID and lists everything it sees\n"
        "with confidence >= MIN (default 0.05), e.g. to see why a bird was not tagged.\n"
        "`captures del untagged` deletes photos on which the detector found nothing at all,\n"
        "`captures del nonbirds` those without a bird (also cats, people, false hits).\n"
        "It says how many photos would go and deletes them only after you answer y.\n"
        "Photos not analyzed yet and photos with species labels are always kept."
    )
    subcommands = ("pause", "resume", "birds", "detect", "del untagged", "del nonbirds")

    async def _delete(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        """Delete analyzed photos without detections / without birds, after a y/N question."""
        kind = DEL_KINDS.get(args[0])
        if kind is None:
            raise UsageError("expected del untagged or del nonbirds")
        out = ConsoleOutput()
        service = ctx.captures
        if service is None:
            return out.info("captures are disabled")
        store = service.store
        what = DEL_WHAT[kind]
        try:
            count, size = await asyncio.to_thread(store.cleanup, kind, dry_run=True)
        except (OSError, RuntimeError) as exc:
            return out.error(f"cleanup failed: {exc}")
        if not count:
            return out.info(f"nothing to delete: no {what}")

        async def delete() -> ConsoleOutput:
            done = ConsoleOutput()
            try:
                deleted, freed = await asyncio.to_thread(store.cleanup, kind)
            except (OSError, RuntimeError) as exc:
                return done.error(f"cleanup failed: {exc}")
            return done.ok(f"deleted {deleted} {what} ({_size(freed)})")

        out.warn(f"{count} {what} ({_size(size)}) will be deleted from the disk for good")
        return out.ask(f"delete {count} photos?", delete)

    async def _detect(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        """Re-run the detector on one stored photo with a low threshold: what does it see?"""
        try:
            capture_id = int(args[0])
            minimum = float(args[1]) if len(args) > 1 else 0.05
        except ValueError:
            raise UsageError("detect takes a capture id and an optional threshold 0-1") from None
        if not 0 < minimum <= 1:
            raise UsageError("the threshold must be between 0 and 1")
        service = ctx.captures
        out = ConsoleOutput()
        tagger = getattr(service, "tagger", None) if service is not None else None
        if tagger is None:
            return out.info("the detector is disabled")
        try:
            found = await asyncio.to_thread(tagger.analyze, capture_id, minimum)
        except (LookupError, RuntimeError, OSError) as exc:
            return out.error(str(exc))
        out.info(f"capture {capture_id}: everything the model sees with confidence >= {minimum:g}")
        if not found:
            return out.warn("nothing at all: check the photo (light, focus, size of the subject)")
        for d in found[:15]:
            x0, y0, x1, y1 = d.box
            level = Level.OK if d.label == "bird" else Level.INFO
            out.add(
                level,
                f"{d.label:<14}{d.score:>4.0%}   box {x0:.2f} {y0:.2f} {x1:.2f} {y1:.2f}"
                f"   ({(x1 - x0) * 100:.0f}% x {(y1 - y0) * 100:.0f}% of the photo)",
            )
        if len(found) > 15:
            out.info(f"... and {len(found) - 15} more")
        return out.info("stored tags are unchanged (they use [detector] confidence)")

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        """Show the status, or pause/resume taking photos."""
        if not args:
            count = 0
        elif args[0] == "birds" and len(args) <= 2:
            count = _birds_count(args)
        elif args[0] in ("pause", "resume") and len(args) == 1:
            count = 0
        elif args[0] == "detect" and 2 <= len(args) <= 3:
            return await self._detect(args[1:], ctx)
        elif args[0] == "del" and len(args) == 2:
            return await self._delete(args[1:], ctx)
        else:
            raise UsageError(
                "expected nothing, pause, resume, birds [N], detect ID [MIN]"
                " or del untagged|nonbirds"
            )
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
                    f"queue {det.get('queue', 0)}"
                    + (
                        f", {det.get('discarded', 0)} without animals deleted"
                        if det.get("keep_only_animals")
                        else ""
                    ),
                )
            )
        labels: dict[str, int] = store.get("labels") or {}
        if labels:
            ranked = sorted(labels.items(), key=lambda kv: (-kv[1], kv[0]))
            out.info(_row("seen", " | ".join(f"{name} {n}" for name, n in ranked)))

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
