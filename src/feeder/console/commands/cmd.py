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
from feeder.protocol.messages import MAX_SEQUENCES, SpinDirection


class CmdCommand(ConsoleCommand):
    """Send a one-shot action (spin, stop, sync) to the STM."""

    name = "cmd"
    summary = "one-shot STM actions: spin, stop, sync"
    usage = "cmd spin [N] | cmd stop | cmd sync [--force]"
    help = (
        "cmd spin           dispense one portion now (`config rev` sequences)\n"
        "cmd spin N         dispense N sequences (1-10), this portion only\n"
        "cmd spin -N        turn N full turns backwards (1-10), e.g. to clear a jam\n"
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
        elif sub == "spin":
            count = _spin_count(rest)
            direction = SpinDirection.REVERSE if count < 0 else SpinDirection.FORWARD
            result = await ctx.service.spin(ctx.actor, direction=direction, sequences=abs(count))
        elif sub == "stop":
            if rest:
                raise UsageError("stop takes no arguments")
            result = await ctx.service.stop(ctx.actor)
        else:
            raise UsageError(f"unknown subcommand: {args[0]}")
        return format_result(result)


def _spin_count(rest: list[str]) -> int:
    """Signed sequence count: 0 = the saved revolution, negative = backwards."""
    if not rest:
        return 0
    error = f"spin takes one optional whole number: 1-{MAX_SEQUENCES}, or negative for backwards"
    if len(rest) > 1:
        raise UsageError(error)
    try:
        count = int(rest[0])
    except ValueError:
        raise UsageError(error) from None
    if not 1 <= abs(count) <= MAX_SEQUENCES:
        raise UsageError(error)
    return count
