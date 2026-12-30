"""Console: parses a command line and dispatches it to the registered commands."""

from __future__ import annotations

import difflib
import logging
import shlex
import time
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from feeder.console.base import (
    CommandContext,
    Confirm,
    ConsoleCommand,
    ConsoleOutput,
    Level,
    UsageError,
    cmd,
)
from feeder.domain.config_store import ConfigError
from feeder.domain.service import ClockNotSynchronizedError, FeederService, GuardWindowError
from feeder.protocol.messages import CommandValidationError

log = logging.getLogger(__name__)

# Errors that mean "the user asked for something invalid": shown as a plain error line.
USER_ERRORS = (ConfigError, CommandValidationError, GuardWindowError, ClockNotSynchronizedError)

CONFIRM_TIMEOUT_S = 60.0
YES = frozenset({"y", "yes", "t", "tak"})
NO = frozenset({"", "n", "no", "nie"})


class Console:
    def __init__(
        self,
        service: FeederService,
        commands: Iterable[ConsoleCommand] | None = None,
        *,
        camera: Any = None,  # CameraService | None
        preview: Any = None,  # MjpegPreview | None
        captures: Any = None,  # CaptureService | None
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.service = service
        self.camera = camera
        self.preview = preview
        self.captures = captures
        self._commands: dict[str, ConsoleCommand] = {}
        self._aliases: dict[str, str] = {}
        self._clock = clock
        self._pending: dict[str | None, tuple[float, Confirm]] = {}  # session -> question
        if commands is None:
            from feeder.console.commands import default_commands

            commands = default_commands()
        for command in commands:
            self.register(command)

    def register(self, command: ConsoleCommand) -> None:
        names = [command.name, *command.aliases]
        for name in names:
            if name in self._commands or name in self._aliases:
                raise ValueError(f"console command name already used: {name}")
        self._commands[command.name] = command
        for alias in command.aliases:
            self._aliases[alias] = command.name

    def get(self, name: str) -> ConsoleCommand | None:
        name = name.lower()
        return self._commands.get(self._aliases.get(name, name))

    @property
    def commands(self) -> list[ConsoleCommand]:
        return sorted(self._commands.values(), key=lambda c: c.name)

    def completions(self) -> list[str]:
        return sorted({c for command in self._commands.values() for c in command.completions()})

    async def execute(
        self, line: str, actor: str | None = None, session: str | None = None
    ) -> ConsoleOutput:
        """Run one line. ``session`` identifies the terminal (browser tab, REPL) so that a
        "y" answers only the question asked in that terminal; None falls back to ``actor``."""
        line = line.strip()
        key = session if session is not None else actor
        now = self._clock()
        self._pending = {k: v for k, v in self._pending.items() if v[0] > now - 600}
        pending = self._pending.pop(key, None)
        prefix = ConsoleOutput()
        if pending is not None:
            asked, action = pending
            answer = line.lower()
            if now - asked > CONFIRM_TIMEOUT_S:
                prefix.warn("the question expired: nothing done, run the command again")
                if answer in YES | NO:
                    return prefix
            elif answer in YES:
                return await self._guarded(action, line)
            elif answer in NO:
                return prefix.info("cancelled: nothing done")
            else:
                prefix.info("cancelled: nothing done")
        out = await self._run_line(line, actor)
        if out.confirm is not None:
            self._pending[key] = (now, out.confirm)
        return prefix.extend(out) if prefix.lines else out

    async def _guarded(
        self, run: Callable[[], Awaitable[ConsoleOutput]], line: str
    ) -> ConsoleOutput:
        try:
            return await run()
        except USER_ERRORS as exc:
            return ConsoleOutput().error(str(exc))
        except Exception as exc:
            log.exception("console command %r failed", line)
            return ConsoleOutput().error(f"internal error: {exc}")

    async def _run_line(self, line: str, actor: str | None) -> ConsoleOutput:
        if not line:
            return ConsoleOutput()
        try:
            words = shlex.split(line)
        except ValueError as exc:
            return ConsoleOutput().error(f"cannot parse the line: {exc}")
        name, args = words[0], words[1:]
        command = self.get(name)
        if command is None:
            return self._unknown(name)
        ctx = CommandContext(
            service=self.service,
            console=self,
            actor=actor,
            camera=self.camera,
            preview=self.preview,
            captures=self.captures,
        )
        try:
            return await command.execute(args, ctx)
        except UsageError as exc:
            out = ConsoleOutput()
            if str(exc):
                out.error(str(exc))
            return out.parts(Level.INFO, "usage: ", cmd(command.usage or command.name))
        except USER_ERRORS as exc:
            return ConsoleOutput().error(str(exc))
        except Exception as exc:
            log.exception("console command %r failed", line)
            return ConsoleOutput().error(f"internal error: {exc}")

    def _unknown(self, name: str) -> ConsoleOutput:
        out = ConsoleOutput().error(f"unknown command: {name}")
        names = [*self._commands, *self._aliases]
        close = difflib.get_close_matches(name.lower(), names, n=1)
        if close:
            out.info(f"did you mean `{close[0]}`?")
        return out.info("type `help` for the list of commands")
