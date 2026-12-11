"""`camera`: state and statistics of the camera and the web preview."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from feeder.console.base import CommandContext, ConsoleCommand, ConsoleOutput, UsageError

STALE_AGE_S = 2.0
LOW_FPS_RATIO = 0.5


def _size(value: Any) -> str:
    return "unknown" if not value else f"{value[0]}x{value[1]}"


class CameraCommand(ConsoleCommand):
    name = "camera"
    aliases = ("cam",)
    summary = "show camera statistics"
    usage = "camera"
    help = "Show the camera state, frame rate, errors and the number of preview viewers."

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        """Print the camera and preview statistics."""
        if args:
            raise UsageError("camera takes no arguments")
        out = ConsoleOutput()
        if ctx.camera is None:
            return out.info("camera is disabled")
        stats: dict[str, Any] = ctx.camera.stats()
        if ctx.preview is not None:
            stats.update(ctx.preview.stats())

        def row(label: str, value: object) -> str:
            return f"{label:<20}{value}"

        backend = stats.get("backend") or "unknown"
        model = stats.get("model")
        out.info(row("backend", f"{backend} ({model})" if model else backend))
        running = bool(stats.get("running"))
        if running:
            out.ok(row("running", "yes"))
        else:
            reason = stats.get("last_error")
            out.error(row("running", f"not running ({reason})" if reason else "not running"))
        out.info(row("main stream", _size(stats.get("main_size"))))
        out.info(row("lores stream", _size(stats.get("lores_size"))))

        requested = stats.get("requested_fps")
        measured = stats.get("fps") or 0.0
        fps_line = row("fps", f"{measured:g} (requested {requested:g})" if requested else measured)
        if running and requested and measured < LOW_FPS_RATIO * requested:
            out.warn(fps_line)
        else:
            out.info(fps_line)

        out.info(row("frames", stats.get("frames", 0)))
        age = stats.get("last_frame_age_s")
        age_line = row("last frame", "never" if age is None else f"{age:.1f} s ago")
        if age is not None and age > STALE_AGE_S:
            out.warn(age_line)
        else:
            out.info(age_line)

        errors = stats.get("errors", 0)
        if errors:
            out.warn(row("errors", errors))
        else:
            out.info(row("errors", errors))

        if ctx.preview is not None:
            out.info(row("viewers", stats.get("viewers", 0)))
            out.info(row("preview frames", stats.get("preview_frames", 0)))
            out.info(row("preview encode", f"{stats.get('preview_encode_ms', 0.0):g} ms"))
        return out
