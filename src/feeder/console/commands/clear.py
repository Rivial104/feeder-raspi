"""The `clear` command."""

from __future__ import annotations

from collections.abc import Sequence

from feeder.console.base import CommandContext, ConsoleCommand, ConsoleOutput


class ClearCommand(ConsoleCommand):
    """Clear the terminal screen."""

    name = "clear"
    aliases = ("cls",)
    summary = "clear the screen"
    usage = "clear"
    help = "Clears the terminal screen."

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        return ConsoleOutput(clear=True)
