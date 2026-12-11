"""The `config` command: desired configuration, applied to the STM by the reconciler."""

from __future__ import annotations

from collections.abc import Sequence

from feeder.console.base import CommandContext, ConsoleCommand, ConsoleOutput, Level, UsageError
from feeder.domain.config_store import parse_hhmm


def _badge(state: str) -> str:
    return f"[{state}]"


class ConfigCommand(ConsoleCommand):
    """Show or change the desired configuration."""

    name = "config"
    summary = "show or change feed times and revolutions"
    usage = "config | config times HH:MM HH:MM HH:MM | config rev <revolutions>"
    help = (
        "config                      show the desired configuration and its sync state\n"
        "config times HH:MM HH:MM HH:MM  set the three daily feed times\n"
        "config rev <number>         set revolutions per portion\n"
        "Changes are saved and the reconciler sends them to the STM."
    )
    subcommands = ("times", "rev")

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        if not args:
            return self._show(ctx)
        sub, rest = args[0].lower(), list(args[1:])
        if sub == "times":
            return self._times(rest, ctx)
        if sub in ("rev", "revolution"):
            return self._rev(rest, ctx)
        raise UsageError(f"unknown subcommand: {args[0]}")

    def _show(self, ctx: CommandContext) -> ConsoleOutput:
        config = ctx.service.config
        sync = ctx.service.state().get("sync", {})

        def level(key: str) -> Level:
            return Level.OK if sync.get(key) == "ok" else Level.WARN

        out = ConsoleOutput()
        rows = (
            ("feed times", " ".join(f"{t:%H:%M}" for t in config.feed_times), "feed_times"),
            ("revolutions", f"{config.revolution:g}", "revolution"),
        )
        for label, value, key in rows:
            out.add(level(key), f"{label:<12}{value}   {_badge(str(sync.get(key, '?')))}")
        out.add(level("time"), f"{'STM clock':<12}{_badge(str(sync.get('time', '?')))}")
        if sync.get("in_sync"):
            return out.ok("in sync with the STM")
        return out.warn("not in sync yet: the reconciler is working on it")

    def _times(self, rest: list[str], ctx: CommandContext) -> ConsoleOutput:
        if len(rest) != 3:
            raise UsageError("exactly 3 times are required")
        times = [parse_hhmm(text) for text in rest]
        change = ctx.service.set_feed_times(times, ctx.actor)
        listed = " ".join(f"{t:%H:%M}" for t in change.config.feed_times)
        out = ConsoleOutput().ok(f"feed times set to {listed}")
        for warning in change.warnings:
            out.warn(warning)
        return out.info("the reconciler will send it to the STM")

    def _rev(self, rest: list[str], ctx: CommandContext) -> ConsoleOutput:
        if len(rest) != 1:
            raise UsageError("exactly 1 value is required")
        try:
            value = float(rest[0])
        except ValueError:
            raise UsageError(f"not a number: {rest[0]}") from None
        change = ctx.service.set_revolution(value, ctx.actor)
        return (
            ConsoleOutput()
            .ok(f"revolutions per portion set to {change.config.revolution:g}")
            .info("the reconciler will send it to the STM")
        )
