"""The `help` command."""

from __future__ import annotations

import re
from collections.abc import Sequence

from feeder.console.base import (
    CommandContext,
    ConsoleCommand,
    ConsoleOutput,
    Level,
    Span,
    UsageError,
    cmd,
)

_COLUMN_GAP = re.compile(r" {2,}")


class HelpCommand(ConsoleCommand):
    """List the commands or describe one."""

    name = "help"
    aliases = ("?",)
    summary = "list commands or show help for one"
    usage = "help [command]"
    help = "Without arguments lists all commands. `help <command>` shows its details."

    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput:
        if len(args) > 1:
            raise UsageError("too many arguments")
        out = ConsoleOutput()
        if not args:
            commands = ctx.console.commands
            width = max((len(c.name) for c in commands), default=0) + 2
            for command in commands:
                out.parts(Level.INFO, cmd(f"{command.name:<{width}}"), command.summary)
            return out.info("`help <command>` for details")
        command = ctx.console.get(args[0])
        if command is None:
            raise UsageError(f"unknown command: {args[0]}")
        out.parts(Level.INFO, "usage: ", cmd(command.usage or command.name))
        if command.aliases:
            parts: list[str | Span] = ["aliases: "]
            for i, alias in enumerate(command.aliases):
                parts += [", "] * (i > 0) + [cmd(alias)]
            out.parts(Level.INFO, *parts)
        for line in command.help.split("\n") if command.help else []:
            _help_line(out, line, (command.name, *command.aliases))
        return out


def _help_line(out: ConsoleOutput, line: str, names: tuple[str, ...]) -> None:
    """A help line like "config push   send ..." gets its command column highlighted."""
    starts_with_command = any(line == n or line.startswith(f"{n} ") for n in names)
    gap = _COLUMN_GAP.search(line)
    if starts_with_command and gap:
        out.parts(Level.INFO, cmd(line[: gap.start()]), line[gap.start() :])
    elif starts_with_command:
        out.parts(Level.INFO, cmd(line))
    else:
        out.info(line)
