"""Tests for the `labels` console command."""

from __future__ import annotations

import json

import pytest

from feeder.console.base import Level, Style
from feeder.console.commands.labels import LabelsCommand
from feeder.console.console import Console
from feeder.settings import CaptureSettings
from feeder.vision.capture import CaptureService
from feeder.vision.motion import MotionDetector
from feeder.vision.store import CaptureStore

BOX = [0.1, 0.1, 0.5, 0.5]


@pytest.fixture
def store(tmp_path):
    s = CaptureStore(tmp_path / "caps", max_bytes=10_000_000)
    s.open()
    yield s
    s.close()


def run(rig, store, line="labels"):
    service = CaptureService(store, MotionDetector(), CaptureSettings()) if store else None
    console = Console(rig.service, commands=[LabelsCommand()], captures=service)
    return console.execute(line, "t")


def _bird(store, i):
    cap = store.add(b"p", b"t", ts=1000 + i, event_id=i, score=0.1, bbox=None, width=1, height=1)
    store.set_detections(cap.id, [{"label": "bird", "score": 0.9, "box": (0, 0, 1, 1)}])
    return cap


async def test_disabled(rig):
    out = await run(rig, None)
    assert [(x.level, x.text) for x in out.lines] == [(Level.INFO, "captures are disabled")]


async def test_output(rig, store):
    caps = [_bird(store, i) for i in range(1, 5)]
    store.set_labels(caps[0].id, [{"box": BOX, "species": "garrulus_glandarius"}], None)
    store.set_labels(
        caps[1].id,
        [{"box": BOX, "species": "parus_major"}, {"box": BOX, "species": "parus_major"}],
        None,
    )
    store.set_labels(caps[2].id, [{"box": BOX, "species": "not_a_bird"}], None)
    out = await run(rig, store)
    lines = [x.text for x in out.lines]
    assert lines[0] == "labeled photos 3, birds still unlabeled 1"
    assert lines[1].startswith("Bogatka · Parus major") and lines[1].endswith("    2")
    assert lines[2].startswith("Sójka · Garrulus glandarius")
    assert lines[3].startswith("To nie ptak ") and "·" not in lines[3]
    assert "/api/dataset.zip" in lines[-1]
    assert any(s.style is Style.CMD for s in out.lines[-1].spans)
    json.dumps(out.to_dict())
