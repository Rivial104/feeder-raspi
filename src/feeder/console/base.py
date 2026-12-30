"""Building blocks of the console: output lines, command context, the command base class."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Sequence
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
    from feeder.vision.capture import CaptureService


class Level(StrEnum):
    INFO = "info"
    OK = "ok"
    WARN = "warn"
    ERROR = "error"


class Style(StrEnum):
    CMD = "cmd"  # a command the user can type: shown in its own colour


@dataclass(frozen=True)
class Span:
    """A piece of a line with its own style (None = the line's colour)."""

    text: str
    style: Style | None = None


def cmd(text: str) -> Span:
    return Span(text, Style.CMD)


_BACKTICKS = re.compile(r"`([^`]+)`")


def spans_from_backticks(text: str) -> tuple[Span, ...]:
    """`status` in a message becomes a CMD span (without the backticks). No backticks: ()."""
    if "`" not in text:
        return ()
    spans: list[Span] = []
    pos = 0
    for match in _BACKTICKS.finditer(text):
        if match.start() > pos:
            spans.append(Span(text[pos : match.start()]))
        spans.append(cmd(match.group(1)))
        pos = match.end()
    if not spans:
        return ()
    if pos < len(text):
        spans.append(Span(text[pos:]))
    return tuple(spans)


@dataclass(frozen=True)
class Line:
    """``text`` is the plain version (backticks kept); ``spans``, when present, is the
    styled version for terminals that can colour parts of a line."""

    level: Level
    text: str
    spans: tuple[Span, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"level": self.level.value, "text": self.text}
        if self.spans:
            data["spans"] = [
                {"text": s.text, "style": s.style.value if s.style else None} for s in self.spans
            ]
        return data


Confirm = Callable[[], Awaitable["ConsoleOutput"]]


@dataclass
class ConsoleOutput:
    """What a command prints. The browser colours lines by level."""

    lines: list[Line] = field(default_factory=list)
    clear: bool = False  # ask the terminal to clear the screen
    # Set by ask(): the console runs it if the next line of the same session answers "y".
    confirm: Confirm | None = field(default=None, repr=False, compare=False)

    def ask(self, question: str, action: Confirm) -> ConsoleOutput:
        """End with a yes/no question; ``action`` runs only after a "y" answer."""
        self.confirm = action
        self.lines.append(Line(Level.WARN, f"{question} [y/N]"))
        return self

    def add(self, level: Level | str, text: str) -> ConsoleOutput:
        # Multi-line text becomes several lines with the same level.
        level = Level(level)  # also validates plain strings like "warn"
        self.lines.extend(
            Line(level, part, spans_from_backticks(part)) for part in text.split("\n")
        )
        return self

    def parts(self, level: Level | str, *parts: str | Span) -> ConsoleOutput:
        """One line built from plain strings and styled spans, e.g.
        ``out.parts(Level.INFO, "usage: ", cmd("status"))``."""
        spans = tuple(p if isinstance(p, Span) else Span(p) for p in parts)
        self.lines.append(Line(Level(level), "".join(s.text for s in spans), spans))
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
        self.confirm = other.confirm or self.confirm
        return self

    @property
    def text(self) -> str:
        return "\n".join(line.text for line in self.lines)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "lines": [line.to_dict() for line in self.lines],
            "clear": self.clear,
        }
        if self.confirm is not None:
            data["confirm"] = True  # the next line answers the question
        return data


class UsageError(Exception):
    """Wrong arguments: the console prints the message and the command's usage."""


@dataclass(frozen=True)
class CommandContext:
    service: FeederService
    console: Console
    actor: str | None = None
    camera: CameraService | None = None
    preview: MjpegPreview | None = None
    captures: CaptureService | None = None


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
