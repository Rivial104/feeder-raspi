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


def tag(service, tags):
    for cid, dets in tags.items():
        service.store.set_detections(
            cid, [{"label": lb, "score": sc, "box": [0.1, 0.1, 0.5, 0.5]} for lb, sc in dets]
        )


class FakeTagger:
    def __init__(self, **stats):
        self._stats = stats

    def stats(self):
        return {"enabled": True, **self._stats}


async def test_detector_disabled_and_no_seen(rig, service):
    out = await console_for(rig, service).execute("captures", "t")
    assert "detector            disabled" in out.text
    assert "seen" not in out.text


async def test_detector_ready_and_seen(rig, service):
    service.tagger = FakeTagger(ready=True, error=None, tagged=12, avg_ms=45.5, queue=2)
    tag(service, {7: [("bird", 0.9)], 6: [("bird", 0.8)], 5: [("cat", 0.7)], 4: [("bird", 0.6)]})
    out = await console_for(rig, service).execute("captures", "t")
    assert "ready, 12 tagged, 45.5 ms avg, queue 2" in out.text
    assert "bird 3 | cat 1" in out.text


async def test_detector_error_warns(rig, service):
    service.tagger = FakeTagger(ready=False, error="model missing", tagged=0, avg_ms=0, queue=0)
    out = await console_for(rig, service).execute("captures", "t")
    line = next(ln for ln in out.lines if ln.text.startswith("detector"))
    assert line.level is Level.WARN
    assert "error: model missing" in line.text


async def test_birds_listing(rig, service):
    tag(service, {7: [("bird", 0.87), ("bird", 0.5)], 5: [("bird", 0.6)], 3: [("cat", 0.9)]})
    out = await console_for(rig, service).execute("captures birds", "t")
    assert [ln.text for ln in out.lines][0].endswith("event 7  bird 87%  (+1 more)")
    assert out.lines[1].text.endswith("event 5  bird 60%")
    assert len(out.lines) == 2


async def test_birds_limit_and_default(rig, service):
    tag(service, {i: [("bird", 0.5)] for i in range(1, 8)})
    console = console_for(rig, service)
    assert len((await console.execute("captures birds", "t")).lines) == 5
    assert len((await console.execute("captures birds 2", "t")).lines) == 2
    assert len((await console.execute("captures birds 50", "t")).lines) == 7


async def test_birds_none_and_disabled(rig, service):
    assert (await console_for(rig, service).execute("captures birds", "t")).text == (
        "no bird photos yet"
    )
    assert (await console_for(rig).execute("captures birds", "t")).text == "captures are disabled"


@pytest.mark.parametrize(
    "line", ["captures birds 0", "captures birds 51", "captures birds x", "captures birds 1 2"]
)
async def test_birds_usage_errors(rig, service, line):
    out = await console_for(rig, service).execute(line, "t")
    assert out.lines[0].level is Level.ERROR


class _StubTagger:
    def __init__(self, found=None, error=None):
        self.found, self.error, self.calls = found or [], error, []

    def analyze(self, capture_id, confidence):
        self.calls.append((capture_id, confidence))
        if self.error:
            raise self.error
        return self.found


async def _run_detect(tmp_path, line, tagger):
    from feeder.console.commands.captures import CapturesCommand
    from feeder.console.console import Console
    from tests.support import ConsoleRig

    rig = ConsoleRig(tmp_path)

    class Service:
        pass

    service = Service()
    service.tagger = tagger
    console = Console(rig.service, commands=[CapturesCommand()], captures=service)
    return await console.execute(line)


async def test_captures_detect_lists_everything(tmp_path):
    from feeder.vision.detector import Detection

    tagger = _StubTagger(
        [
            Detection("book", 73, 0.81, (0.1, 0.2, 0.9, 0.8)),
            Detection("bird", 14, 0.12, (0.4, 0.3, 0.6, 0.5)),
        ]
    )
    out = await _run_detect(tmp_path, "captures detect 42", tagger)
    assert tagger.calls == [(42, 0.05)]
    assert "book" in out.text and "81%" in out.text and "bird" in out.text
    out.to_dict()


async def test_captures_detect_threshold_and_errors(tmp_path):
    tagger = _StubTagger(error=LookupError("no capture with id 7"))
    out = await _run_detect(tmp_path, "captures detect 7 0.3", tagger)
    assert tagger.calls == [(7, 0.3)]
    assert "no capture" in out.text
    usage = await _run_detect(tmp_path, "captures detect x", _StubTagger())
    assert usage.lines[-1].text.startswith("usage: captures")
    nothing = await _run_detect(tmp_path, "captures detect 3", _StubTagger([]))
    assert "nothing at all" in nothing.text


def _tag(store, capture_id, *labels):
    store.set_detections(
        capture_id, [{"label": lb, "score": 0.9, "box": (0.1, 0.1, 0.2, 0.2)} for lb in labels]
    )


@pytest.fixture
def mixed(service):
    """ids 1-7: 1 bird, 2 cat, 3 bench, 4 nothing, 5 nothing but labelled, 6 nothing,
    7 not analyzed yet."""
    store = service.store
    _tag(store, 1, "bird", "bench")
    _tag(store, 2, "cat")
    _tag(store, 3, "bench")
    _tag(store, 4)
    _tag(store, 5)
    store.set_labels(5, [{"box": [0.1, 0.1, 0.3, 0.3], "species": "parus_major"}], "me")
    _tag(store, 6)
    return service


def _ids(service):
    return sorted(c.id for c in service.store.recent(50))


async def test_del_asks_and_n_keeps_everything(rig, mixed):
    console = console_for(rig, mixed)
    out = await console.execute("captures del nonbirds", "t")
    assert "4 photos without a detected bird" in out.text
    assert out.lines[-1].text == "delete 4 photos? [y/N]"
    assert out.to_dict()["confirm"] is True
    assert _ids(mixed) == [1, 2, 3, 4, 5, 6, 7]
    answer = await console.execute("n", "t")
    assert "cancelled" in answer.text
    assert _ids(mixed) == [1, 2, 3, 4, 5, 6, 7]
    late = await console.execute("y", "t")  # the question was answered already
    assert "unknown command" in late.text
    assert _ids(mixed) == [1, 2, 3, 4, 5, 6, 7]


@pytest.mark.parametrize("answer", ["", "nie", "N", "status"])
async def test_del_anything_but_yes_cancels(rig, mixed, answer):
    console = console_for(rig, mixed)
    await console.execute("captures del untagged", "t")
    out = await console.execute(answer, "t")
    assert "cancelled" in out.text
    assert _ids(mixed) == [1, 2, 3, 4, 5, 6, 7]


async def test_del_untagged_y_deletes_only_empty(rig, mixed):
    files = [mixed.store.file_path(mixed.store.get(i)) for i in (4, 6)]
    console = console_for(rig, mixed)
    await console.execute("captures del untagged", "t")
    out = await console.execute("y", "t")
    assert out.text == "deleted 2 photos with no detection at all (0.0 MB)"
    assert out.lines[-1].level is Level.OK
    assert _ids(mixed) == [1, 2, 3, 5, 7]
    assert not any(f.exists() for f in files)


@pytest.mark.parametrize("answer", ["y", "yes", "T", "tak"])
async def test_del_nonbirds_yes_keeps_birds_labelled_and_pending(rig, mixed, answer):
    console = console_for(rig, mixed)
    await console.execute("captures del nonbirds", "t")
    out = await console.execute(answer, "t")
    assert "deleted 4 photos without a detected bird" in out.text
    assert _ids(mixed) == [1, 5, 7]
    again = await console.execute("captures del nonbirds", "t")
    assert "nothing to delete" in again.text
    assert again.confirm is None


async def test_del_accepts_untaged_spelling(rig, mixed):
    out = await console_for(rig, mixed).execute("captures del untaged", "t")
    assert "2 photos with no detection at all" in out.text


@pytest.mark.parametrize(
    "line", ["captures del", "captures del birds", "captures del untagged yes"]
)
async def test_del_bad_usage(rig, mixed, line):
    out = await console_for(rig, mixed).execute(line, "t")
    assert any(line.level is Level.ERROR for line in out.lines)
    assert out.confirm is None
    assert _ids(mixed) == [1, 2, 3, 4, 5, 6, 7]
