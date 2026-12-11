"""Tests for the `captures` console command."""

from __future__ import annotations

import json
import time

import pytest

from feeder.console.base import Level, Style
from feeder.console.commands.captures import CapturesCommand
from feeder.console.console import Console
from feeder.settings import CaptureSettings
from feeder.vision.capture import CaptureService
from feeder.vision.motion import MotionDetector
from feeder.vision.store import CaptureStore

NOW = time.time()


@pytest.fixture
def service(tmp_path):
    store = CaptureStore(tmp_path / "caps", max_bytes=5 * 1024**3)
    store.open()
    for i in range(7):
        store.add(
            b"P" * 1000,
            b"T" * 100,
            ts=NOW - 60 + i,
            event_id=i + 1,
            score=0.0123,
            bbox=None,
            width=1920,
            height=1080,
        )
    yield CaptureService(store, MotionDetector(), CaptureSettings())
    store.close()


def console_for(rig, captures=None) -> Console:
    return Console(rig.service, commands=[CapturesCommand()], captures=captures)


async def test_disabled(rig):
    out = await console_for(rig).execute("captures", "t")
    assert [(line.level, line.text) for line in out.lines] == [
        (Level.INFO, "captures are disabled")
    ]


async def test_status_lines(rig, service):
    out = await console_for(rig, service).execute("captures", "t")
    text = out.text
    for label in ("enabled", "active", "recording now", "last motion score", "photos saved"):
        assert label in text
    assert "none yet" in text
    assert "7 photos, 7 today" in text
    assert "MB of 5.0 GB" in text
    assert "oldest" in text and "newest" in text
    assert all(line.level is Level.INFO for line in out.lines)


async def test_recent_list_newest_first_and_limited(rig, service):
    out = await console_for(rig, service).execute("cap", "t")
    rows = [line.text for line in out.lines if "event" in line.text]
    assert len(rows) == 5
    assert "event 7  score 0.012  1920x1080" in rows[0]
    assert "event 3" in rows[-1]


async def test_paused_and_errors_warn(rig, service):
    service.set_paused(True)
    service.errors = 2
    out = await console_for(rig, service).execute("captures", "t")
    warned = [line for line in out.lines if line.level is Level.WARN]
    assert any("paused" in line.text for line in warned)
    assert any(line.text.startswith("errors") for line in warned)
    paused = next(line for line in warned if "paused" in line.text)
    assert any(s.style is Style.CMD and s.text == "captures resume" for s in paused.spans)


async def test_pause_and_resume(rig, service):
    console = console_for(rig, service)
    out = await console.execute("captures pause", "t")
    assert service.paused is True
    assert [line.level for line in out.lines] == [Level.OK]
    out = await console.execute("captures resume", "t")
    assert service.paused is False
    assert [line.level for line in out.lines] == [Level.OK]


async def test_pause_when_disabled(rig):
    out = await console_for(rig).execute("captures pause", "t")
    assert out.text == "captures are disabled"


@pytest.mark.parametrize("line", ["captures bogus", "captures pause now"])
async def test_usage_error(rig, service, line):
    out = await console_for(rig, service).execute(line, "t")
    assert out.lines[0].level is Level.ERROR
    assert "usage" in out.text
    assert service.paused is False


async def test_output_serialises(rig, service):
    service.set_paused(True)
    out = await console_for(rig, service).execute("captures", "t")
    data = json.loads(json.dumps(out.to_dict()))
    assert data["lines"][0]["level"] == "warn"
    assert any("spans" in line for line in data["lines"])
