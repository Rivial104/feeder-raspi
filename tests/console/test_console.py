"""Console dispatching and error handling, with stub commands."""

import pytest

from feeder.console.base import (
    ConsoleCommand,
    ConsoleOutput,
    Level,
    UsageError,
    format_result,
)
from feeder.console.console import Console
from feeder.console.repl import render
from feeder.domain.config_store import ConfigError
from feeder.link.stm_link import CommandResult, Outcome
from feeder.protocol.messages import Spin


class Echo(ConsoleCommand):
    name = "echo"
    aliases = ("say",)
    summary = "print the arguments"
    usage = "echo WORDS..."
    subcommands = ("loud",)

    async def execute(self, args, ctx):
        if not args:
            raise UsageError("nothing to say")
        return ConsoleOutput().info(" ".join(args)).info(f"actor={ctx.actor}")


class Broken(ConsoleCommand):
    name = "broken"
    usage = "broken"

    def __init__(self, exc):
        self.exc = exc

    async def execute(self, args, ctx):
        raise self.exc


def make(*commands):
    return Console(service=None, commands=commands)


async def test_dispatch_with_quotes_and_actor():
    out = await make(Echo()).execute('echo "hello world" x', actor="ann")
    assert [line.text for line in out.lines] == ["hello world x", "actor=ann"]


async def test_alias_and_case_insensitive():
    console = make(Echo())
    assert (await console.execute("SAY hi")).lines[0].text == "hi"


async def test_empty_line():
    assert (await make(Echo()).execute("   ")).lines == []


async def test_unknown_command_suggests():
    out = await make(Echo()).execute("ecoh hi")
    assert out.lines[0].level is Level.ERROR
    assert "did you mean `echo`?" in out.text


async def test_usage_error_prints_usage():
    out = await make(Echo()).execute("echo")
    assert out.lines[0] == out.lines[0].__class__(Level.ERROR, "nothing to say")
    assert out.lines[1].text == "usage: echo WORDS..."


async def test_unbalanced_quotes():
    out = await make(Echo()).execute('echo "oops')
    assert out.lines[0].level is Level.ERROR


async def test_user_error_is_plain_error():
    out = await make(Broken(ConfigError("bad time"))).execute("broken")
    assert out.text == "bad time"
    assert out.lines[0].level is Level.ERROR


async def test_unexpected_error_is_contained(caplog):
    out = await make(Broken(RuntimeError("boom"))).execute("broken")
    assert out.text == "internal error: boom"
    assert "console command" in caplog.text


def test_duplicate_names_rejected():
    with pytest.raises(ValueError):
        make(Echo(), Echo())


def test_completions():
    assert make(Echo()).completions() == ["echo", "echo loud"]


def test_output_to_dict_and_multiline():
    out = ConsoleOutput().ok("a\nb")
    assert out.to_dict() == {
        "lines": [{"level": "ok", "text": "a"}, {"level": "ok", "text": "b"}],
        "clear": False,
    }


@pytest.mark.parametrize(
    ("outcome", "code", "levels", "needle"),
    [
        (Outcome.ACK, None, ["ok"], "ACK"),
        (Outcome.NACK, 3, ["error", "error"], "queue is full"),
        (Outcome.NACK, 99, ["error"], "code 99"),
        (Outcome.TIMEOUT, None, ["warn", "warn"], "status"),
    ],
)
def test_format_result(outcome, code, levels, needle):
    out = format_result(CommandResult(Spin(), outcome, 5, 3, 0.6, code))
    assert [line.level.value for line in out.lines] == levels
    assert needle in out.text


def test_render_colors():
    out = ConsoleOutput().ok("fine").info("plain")
    assert render(out, color=True) == "\033[32mfine\033[0m\nplain"
    assert render(out, color=False) == "fine\nplain"
