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


class Wipe(ConsoleCommand):
    """Asks before doing anything; counts how often the action ran."""

    name = "wipe"
    usage = "wipe"

    def __init__(self):
        self.runs = 0

    async def execute(self, args, ctx):
        async def action():
            self.runs += 1
            if args == ["boom"]:
                raise RuntimeError("disk on fire")
            return ConsoleOutput().ok("wiped")

        return ConsoleOutput().info("about to wipe").ask("wipe it?", action)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def wipe_console(service):
    wipe, clock = Wipe(), Clock()
    return Console(service, commands=[wipe, Echo()], clock=clock), wipe, clock


async def test_confirm_yes_runs_the_action_once(rig):
    console, wipe, _ = wipe_console(rig.service)
    out = await console.execute("wipe", "alice", session="tab1")
    assert out.text == "about to wipe\nwipe it? [y/N]"
    assert out.lines[-1].level is Level.WARN
    assert out.to_dict()["confirm"] is True
    assert wipe.runs == 0
    done = await console.execute(" Y ", "alice", session="tab1")
    assert done.text == "wiped" and "confirm" not in done.to_dict()
    assert wipe.runs == 1
    again = await console.execute("y", "alice", session="tab1")
    assert "unknown command: y" in again.text
    assert wipe.runs == 1


async def test_confirm_is_per_session(rig):
    console, wipe, _ = wipe_console(rig.service)
    await console.execute("wipe", "alice", session="tab1")
    other = await console.execute("y", "alice", session="tab2")
    assert "unknown command" in other.text
    assert wipe.runs == 0
    await console.execute("y", "alice", session="tab1")
    assert wipe.runs == 1


async def test_confirm_session_defaults_to_actor(rig):
    console, wipe, _ = wipe_console(rig.service)
    await console.execute("wipe", "alice")
    await console.execute("y", "bob")
    assert wipe.runs == 0
    await console.execute("y", "alice")
    assert wipe.runs == 1


async def test_other_command_cancels_and_still_runs(rig):
    console, wipe, _ = wipe_console(rig.service)
    await console.execute("wipe", "alice", session="s")
    out = await console.execute("echo hi", "alice", session="s")
    assert out.text == "cancelled: nothing done\nhi\nactor=alice"
    await console.execute("y", "alice", session="s")
    assert wipe.runs == 0


async def test_question_expires(rig):
    console, wipe, clock = wipe_console(rig.service)
    await console.execute("wipe", "alice", session="s")
    clock.now += 61
    out = await console.execute("y", "alice", session="s")
    assert "expired" in out.text
    assert wipe.runs == 0


async def test_new_question_after_cancel_keeps_confirm_flag(rig):
    console, wipe, _ = wipe_console(rig.service)
    await console.execute("wipe", "alice", session="s")
    out = await console.execute("wipe", "alice", session="s")
    assert out.text.startswith("cancelled: nothing done\nabout to wipe")
    assert out.to_dict()["confirm"] is True
    await console.execute("tak", "alice", session="s")
    assert wipe.runs == 1


async def test_failing_action_is_reported(rig):
    console, wipe, _ = wipe_console(rig.service)
    await console.execute("wipe boom", "alice", session="s")
    out = await console.execute("y", "alice", session="s")
    assert out.text == "internal error: disk on fire"
    assert wipe.runs == 1
