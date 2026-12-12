"""Every built-in command, in the states that matter, must produce JSON-ready output."""

import json

import pytest

from feeder.protocol.messages import LogicState

LINES = [
    "help",
    "help cmd",
    "status",
    "cmd spin",
    "cmd spin -1",
    "cmd spin 3",
    "cmd unjam 30",
    "cmd stop",
    "cmd sync --force",
    "config",
    "config times 07:00 12:00 17:00",
    "config rev 2",
    "link",
    "log",
    "log 5 --level warn",
    "clear",
    "nonsense",
    "cmd",
]


@pytest.mark.parametrize("with_status", [False, True])
@pytest.mark.parametrize("line", LINES)
async def test_output_serializes(rig, line, with_status):
    if with_status:
        rig.link.set_status(LogicState.NO_HB)
        rig.clock.synchronized = False
    out = await rig.run(line)
    json.dumps(out.to_dict())  # what the WebSocket sends
    assert out.lines or out.clear
