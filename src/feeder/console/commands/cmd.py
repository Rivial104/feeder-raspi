"""The `cmd` command: one-shot actions sent to the STM."""

from __future__ import annotations

from collections.abc import Sequence

from feeder.console.base import (
    CommandContext,
    ConsoleCommand,
    ConsoleOutput,
    UsageError,
    format_result,
)


class CmdCommand(ConsoleCommand):
    """Send a one-shot action (spin, stop, sync) to the STM."""

    name = "cmd"
    summary = "one-shot STM actions: spin, stop, sync"
    usage = "cmd spin | cmd stop | cmd sync [--force]"
    help = (
        "cmd spin           dispense one portion now\n"
        "cmd stop           stop the motor\n"
        "cmd sync [--force] set the STM clock from the Raspberry Pi clock\n"
        "                   --force bypasses the guard window and the NTP check\n"
        "Settings (feed times, revolutions) are changed with `config`, not `cmd`: "
        "the reconciler would revert a raw setting."
    )
    subcommands = ("spin", "stop", "sync")

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        if not args:
            raise UsageError("missing subcommand")
        sub, rest = args[0].lower(), list(args[1:])
        if sub == "sync":
            if rest not in ([], ["--force"]):
                raise UsageError("sync takes only the optional --force")
            result = await ctx.service.sync_time(ctx.actor, force=bool(rest))
        elif sub in ("spin", "stop"):
            if rest:
                raise UsageError(f"{sub} takes no arguments")
            action = ctx.service.spin if sub == "spin" else ctx.service.stop
            result = await action(ctx.actor)
        else:
            raise UsageError(f"unknown subcommand: {args[0]}")
        return format_result(result)
