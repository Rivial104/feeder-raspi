"""Tests for the `stats` console command."""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from feeder.console.base import Level, Style
from feeder.console.commands.stats import StatsCommand
from feeder.console.console import Console
from feeder.settings import CaptureSettings
from feeder.vision.capture import CaptureService
from feeder.vision.motion import MotionDetector
from feeder.vision.store import CaptureStore


def _local(days_ago: int, hour: int, minute: int = 0) -> float:
    day = datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (day - timedelta(days=days_ago)).timestamp()


def _seed(store, ts, event_id, label="bird"):
    cap = store.add(b"p", b"t", ts=ts, event_id=event_id, score=0.1, bbox=None, width=1, height=1)
    store.set_detections(cap.id, [{"label": label, "score": 0.9, "box": (0, 0, 1, 1)}])


@pytest.fixture
def store(tmp_path):
    s = CaptureStore(tmp_path / "caps", max_bytes=10_000_000)
    s.open()
    yield s
    s.close()


def run(rig, store, line):
    service = CaptureService(store, MotionDetector(), CaptureSettings()) if store else None
    console = Console(rig.service, commands=[StatsCommand()], captures=service)
    return console.execute(line, "t")


async def test_disabled(rig):
    out = await run(rig, None, "stats")
    assert [(x.level, x.text) for x in out.lines] == [(Level.INFO, "captures are disabled")]


async def test_empty(rig, store):
    _seed(store, _local(0, 9), 1, "cat")
    out = await run(rig, store, "stats")
    assert [(x.level, x.text) for x in out.lines] == [(Level.INFO, "no bird visits yet")]


async def test_output(rig, store):
    for i, (d, h) in enumerate([(0, 8), (0, 8), (0, 8), (0, 13), (1, 8), (1, 10)]):
        _seed(store, _local(d, h, i), i + 1)
    out = await run(rig, store, "stats 3")
    lines = [x.text for x in out.lines]
    assert lines[0] == "bird visits, last 3 days: total 6, today 4, busiest hour 08:00"
    hours = lines[1:25]
    assert hours[8].startswith("08 ") and hours[8].endswith(" 4 ← feed")
    assert hours[8].count("█") == 30
    assert hours[13].endswith(" 1 ← feed") and hours[13].count("█") == 8
    assert hours[10] == hours[10].rstrip() and "←" not in hours[10]
    assert hours[0] == "00  0"
    assert hours[18].endswith(" 0 ← feed")
    today = datetime.now()
    daily = lines[26:29]
    assert daily[-1] == f"{today:%a %d.%m} {'█' * 30} 4"
    assert daily[0].endswith(" 0") and "█" not in daily[0]
    assert "captures birds" in lines[-1]
    assert any(s.style is Style.CMD for s in out.lines[-1].spans)
    json.dumps(out.to_dict())


@pytest.mark.parametrize("line", ["stats 0", "stats 91", "stats x", "stats 1 2", "stats -3"])
async def test_usage_errors(rig, store, line):
    out = await run(rig, store, line)
    assert out.lines[0].level is Level.ERROR
