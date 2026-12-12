"""The `config` command: show the saved configuration, change it and send it to the STM."""

from __future__ import annotations

from collections.abc import Sequence

from feeder.console.base import (
    CommandContext,
    ConsoleCommand,
    ConsoleOutput,
    Level,
    UsageError,
    format_result,
)
from feeder.domain.config_store import parse_hhmm
from feeder.domain.service import AppliedChange
from feeder.link.stm_link import CommandResult, Outcome


def _badge(state: str) -> str:
    return f"[{state}]"


class ConfigCommand(ConsoleCommand):
    """Show or change the desired configuration."""

    name = "config"
    summary = "show or change feed times and sequences per portion"
    usage = "config | config times HH:MM HH:MM HH:MM | config rev <1-10> | config push"
    help = (
        "config                          show the saved configuration and its sync state\n"
        "config times HH:MM HH:MM HH:MM  set the three daily feed times\n"
        "config rev <1-10>               set feeding sequences per portion\n"
        "                                (1 sequence = 1/4 turn back + 1 turn forward)\n"
        "config push                     send the saved configuration to the STM again\n"
        "`times` and `rev` send the value to the STM at once and show its answer; the value\n"
        "is saved unless the STM rejects it. Without an answer it is saved anyway and the\n"
        "reconciler keeps sending it until the STM reports it (also after an STM reset)."
    )
    subcommands = ("times", "rev", "push")

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        if not args:
            return self._show(ctx)
        sub, rest = args[0].lower(), list(args[1:])
        if sub == "times":
            return await self._times(rest, ctx)
        if sub in ("rev", "revolution"):
            return await self._rev(rest, ctx)
        if sub == "push":
            return await self._push(rest, ctx)
        raise UsageError(f"unknown subcommand: {args[0]}")

    def _show(self, ctx: CommandContext) -> ConsoleOutput:
        config = ctx.service.config
        sync = ctx.service.state().get("sync", {})

        def level(key: str) -> Level:
            return Level.OK if sync.get(key) == "ok" else Level.WARN

        out = ConsoleOutput()
        rows = (
            ("feed times", " ".join(f"{t:%H:%M}" for t in config.feed_times), "feed_times"),
            ("sequences", f"{config.revolution:g}", "revolution"),
        )
        for label, value, key in rows:
            out.add(level(key), f"{label:<12}{value}   {_badge(str(sync.get(key, '?')))}")
        out.add(level("time"), f"{'STM clock':<12}{_badge(str(sync.get('time', '?')))}")
        if sync.get("in_sync"):
            return out.ok("in sync with the STM")
        return out.warn("not in sync yet: the reconciler is working on it")

    async def _times(self, rest: list[str], ctx: CommandContext) -> ConsoleOutput:
        if len(rest) != 3:
            raise UsageError("exactly 3 times are required")
        times = [parse_hhmm(text) for text in rest]
        applied = await ctx.service.apply_feed_times(times, ctx.actor)
        listed = " ".join(f"{t:%H:%M}" for t in times)
        return _applied_output(applied, f"feed times set to {listed}", "feed times")

    async def _rev(self, rest: list[str], ctx: CommandContext) -> ConsoleOutput:
        if len(rest) != 1:
            raise UsageError("exactly 1 value is required")
        try:
            value = int(rest[0])
        except ValueError:
            raise UsageError(f"not a whole number: {rest[0]}") from None
        applied = await ctx.service.apply_revolution(value, ctx.actor)
        return _applied_output(applied, f"sequences per portion set to {value}", "sequences")

    async def _push(self, rest: list[str], ctx: CommandContext) -> ConsoleOutput:
        if rest:
            raise UsageError("config push takes no arguments")
        out = ConsoleOutput()
        for result in await ctx.service.push_config(ctx.actor):
            out.extend(_result_lines(result))
        return out


def _result_lines(result: CommandResult) -> ConsoleOutput:
    if result.outcome is Outcome.TIMEOUT:
        # Unlike SPIN, repeating a setting is harmless: no need to warn about duplicates.
        return ConsoleOutput().warn(f"{result.describe()}: the STM did not answer")
    return format_result(result)


def _applied_output(applied: AppliedChange, saved_text: str, what: str) -> ConsoleOutput:
    out = ConsoleOutput()
    if applied.change is None:
        out.extend(_result_lines(applied.result))
        return out.error(f"{what} NOT saved: the STM rejected them")
    out.ok(saved_text)
    for warning in applied.change.warnings:
        out.warn(warning)
    out.extend(_result_lines(applied.result))
    if applied.result.outcome is Outcome.TIMEOUT:
        out.info("saved: the reconciler will send it again when the STM answers")
    return out
