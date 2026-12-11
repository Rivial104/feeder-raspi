"""The `help` command."""

from __future__ import annotations

from collections.abc import Sequence

from feeder.console.base import CommandContext, ConsoleCommand, ConsoleOutput, UsageError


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
                out.info(f"{command.name:<{width}}{command.summary}")
            return out.info("help <command> for details")
        command = ctx.console.get(args[0])
        if command is None:
            raise UsageError(f"unknown command: {args[0]}")
        out.info(f"usage: {command.usage or command.name}")
        if command.aliases:
            out.info(f"aliases: {', '.join(command.aliases)}")
        if command.help:
            out.info(command.help)
        return out
