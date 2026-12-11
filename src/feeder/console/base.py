"""Building blocks of the console: output lines, command context, the command base class."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from feeder.link.stm_link import CommandResult, Outcome
from feeder.protocol.messages import NackCode

if TYPE_CHECKING:
    from feeder.camera.preview import MjpegPreview
    from feeder.camera.service import CameraService
    from feeder.console.console import Console
    from feeder.domain.service import FeederService


class Level(StrEnum):
    INFO = "info"
    OK = "ok"
    WARN = "warn"
    ERROR = "error"


@dataclass(frozen=True)
class Line:
    level: Level
    text: str


@dataclass
class ConsoleOutput:
    """What a command prints. The browser colours lines by level."""

    lines: list[Line] = field(default_factory=list)
    clear: bool = False  # ask the terminal to clear the screen

    def add(self, level: Level | str, text: str) -> ConsoleOutput:
        # Multi-line text becomes several lines with the same level.
        level = Level(level)  # also validates plain strings like "warn"
        self.lines.extend(Line(level, part) for part in text.split("\n"))
        return self

    def info(self, text: str) -> ConsoleOutput:
        return self.add(Level.INFO, text)

    def ok(self, text: str) -> ConsoleOutput:
        return self.add(Level.OK, text)

    def warn(self, text: str) -> ConsoleOutput:
        return self.add(Level.WARN, text)

    def error(self, text: str) -> ConsoleOutput:
        return self.add(Level.ERROR, text)

    def extend(self, other: ConsoleOutput) -> ConsoleOutput:
        self.lines.extend(other.lines)
        self.clear = self.clear or other.clear
        return self

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lines": [{"level": line.level.value, "text": line.text} for line in self.lines],
            "clear": self.clear,
        }


class UsageError(Exception):
    """Wrong arguments: the console prints the message and the command's usage."""


@dataclass(frozen=True)
class CommandContext:
    service: FeederService
    console: Console
    actor: str | None = None
    camera: CameraService | None = None
    preview: MjpegPreview | None = None


class ConsoleCommand(ABC):
    """One console command. Subclasses set the class attributes and implement execute()."""

    name: str = ""
    aliases: tuple[str, ...] = ()
    summary: str = ""  # one line, shown by `help`
    usage: str = ""  # e.g. "config times HH:MM HH:MM HH:MM"
    help: str = ""  # longer text, shown by `help <name>`
    subcommands: tuple[str, ...] = ()  # used for tab completion, e.g. ("spin", "stop")

    @abstractmethod
    async def execute(self, args: Sequence[str], ctx: CommandContext) -> ConsoleOutput: ...

    def completions(self) -> list[str]:
        return [self.name, *(f"{self.name} {sub}" for sub in self.subcommands)]


NACK_MEANING = {
    NackCode.BAD_MESSAGE: "STM did not accept the message (bug on the Raspberry Pi side)",
    NackCode.BAD_VALUE: "value out of range",
    NackCode.BUSY: "busy: the feeding queue is full, try later",
}


def format_result(result: CommandResult) -> ConsoleOutput:
    """Turn a CommandResult into console lines with the right level and advice."""
    out = ConsoleOutput()
    if result.outcome is Outcome.ACK:
        return out.ok(result.describe())
    if result.outcome is Outcome.NACK:
        out.error(result.describe())
        try:
            meaning = NACK_MEANING.get(NackCode(result.nack_code))
        except ValueError:
            meaning = None
        if meaning:
            out.error(meaning)
        return out
    out.warn(result.describe())
    return out.warn(
        "No reply from the STM. The command may still have been executed: "
        "check `status` before repeating it."
    )
