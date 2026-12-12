"""Built-in console commands."""

from __future__ import annotations

from feeder.console.base import ConsoleCommand


def default_commands() -> list[ConsoleCommand]:
    from feeder.console.commands.camera import CameraCommand
    from feeder.console.commands.captures import CapturesCommand
    from feeder.console.commands.clear import ClearCommand
    from feeder.console.commands.cmd import CmdCommand
    from feeder.console.commands.config import ConfigCommand
    from feeder.console.commands.help import HelpCommand
    from feeder.console.commands.labels import LabelsCommand
    from feeder.console.commands.link import LinkCommand
    from feeder.console.commands.log import LogCommand
    from feeder.console.commands.stats import StatsCommand
    from feeder.console.commands.status import StatusCommand

    return [
        HelpCommand(),
        StatusCommand(),
        CmdCommand(),
        ConfigCommand(),
        LinkCommand(),
        CameraCommand(),
        CapturesCommand(),
        LabelsCommand(),
        StatsCommand(),
        LogCommand(),
        ClearCommand(),
    ]
