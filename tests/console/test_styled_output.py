"""Command highlighting: styled spans in console output."""

from feeder.console.base import ConsoleOutput, Level, Span, Style, cmd, spans_from_backticks
from feeder.console.repl import CMD_COLOR, RESET, render


def test_backticks_become_cmd_spans():
    spans = spans_from_backticks("type `help` or `status` now")
    assert spans == (
        Span("type "),
        cmd("help"),
        Span(" or "),
        cmd("status"),
        Span(" now"),
    )
    assert spans_from_backticks("no commands here") == ()
    assert spans_from_backticks("a lone ` backtick") == ()


def test_plain_text_keeps_backticks_and_dict_has_spans():
    out = ConsoleOutput().warn("check `status` first")
    line = out.lines[0]
    assert line.text == "check `status` first"
    assert out.to_dict()["lines"][0]["spans"] == [
        {"text": "check ", "style": None},
        {"text": "status", "style": "cmd"},
        {"text": " first", "style": None},
    ]


def test_lines_without_commands_have_no_spans_key():
    assert "spans" not in ConsoleOutput().info("plain").to_dict()["lines"][0]


def test_parts_builds_text_and_spans():
    out = ConsoleOutput().parts(Level.INFO, "usage: ", cmd("cmd spin"))
    assert out.lines[0].text == "usage: cmd spin"
    assert out.lines[0].spans[1].style is Style.CMD


def test_repl_colours_commands():
    out = ConsoleOutput().parts(Level.INFO, "usage: ", cmd("status"))
    assert render(out, color=True) == f"usage: {CMD_COLOR}status{RESET}{RESET}"
    assert render(out, color=False) == "usage: status"
    warn = render(ConsoleOutput().warn("see `log`"), color=True)
    assert f"{CMD_COLOR}log{RESET}\033[33m" in warn


def cmd_texts(line):
    return [s.text for s in line.spans if s.style is Style.CMD]


async def test_help_list_highlights_every_command(rig):
    out = await rig.run("help")
    rows = out.lines[:-1]
    assert rows and all(cmd_texts(r) for r in rows)
    assert [cmd_texts(r)[0].strip() for r in rows] == sorted(c.name for c in rig.console.commands)
    assert cmd_texts(out.lines[-1]) == ["help <command>"]


async def test_help_for_command_highlights_usage_and_examples(rig):
    out = await rig.run("help config")
    assert out.lines[0].text.startswith("usage: ")
    assert cmd_texts(out.lines[0]) == [rig.console.get("config").usage]
    highlighted = [cmd_texts(line)[0] for line in out.lines[1:] if cmd_texts(line)]
    assert "config push" in highlighted
    assert "config times HH:MM HH:MM HH:MM" in highlighted
    # the free-text explanation lines are not highlighted as a whole
    prose = [line for line in out.lines if line.text.startswith("`times` and `rev`")]
    assert prose and cmd_texts(prose[0]) == ["times", "rev"]


async def test_help_aliases_are_highlighted(rig):
    out = await rig.run("help status")
    alias_line = next(line for line in out.lines if line.text.startswith("aliases:"))
    assert cmd_texts(alias_line) == ["st"]


async def test_usage_error_highlights_usage(rig):
    out = await rig.run("cmd")
    assert out.lines[-1].text.startswith("usage: cmd")
    assert cmd_texts(out.lines[-1])
