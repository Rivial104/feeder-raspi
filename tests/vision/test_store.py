"""Tests for the capture store."""

from __future__ import annotations

import os
import re
import threading
from datetime import datetime
from pathlib import Path

import pytest

from feeder.vision.store import CaptureStore

NOW = datetime.now().replace(hour=12, minute=0, second=0, microsecond=123000).timestamp()
YESTERDAY = NOW - 86400


@pytest.fixture
def store(tmp_path: Path):
    s = CaptureStore(tmp_path / "data", max_bytes=10_000_000)
    s.open()
    yield s
    s.close()


def _add(s: CaptureStore, ts: float = NOW, event_id: int = 1, photo: bytes = b"P" * 100, **kw):
    kw.setdefault("score", 0.5)
    kw.setdefault("bbox", None)
    return s.add(photo, b"T" * 10, ts=ts, event_id=event_id, width=640, height=480, **kw)


def test_invalid_max_bytes(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        CaptureStore(tmp_path, 0)


def test_open_close_idempotent_and_persistent(tmp_path: Path) -> None:
    s = CaptureStore(tmp_path / "d", 1000)
    s.open()
    s.open()
    _add(s)
    s.close()
    s.close()
    s2 = CaptureStore(tmp_path / "d", 1000)
    s2.open()
    assert (tmp_path / "d" / "captures.db").exists()
    assert s2.stats()["count"] == 1
    s2.close()


def test_add_writes_files_and_row(store: CaptureStore) -> None:
    cap = _add(store, event_id=7, score=0.12345, bbox=(0.1, 0.2, 0.3, 0.4), photo=b"photo!")
    day = datetime.fromtimestamp(NOW).strftime("%Y-%m-%d")
    assert re.fullmatch(rf"{day}/120000-123-e7-{cap.id}\.jpg", cap.path)
    assert cap.thumb_path == cap.path.replace(".jpg", ".thumb.jpg")
    assert store.file_path(cap).read_bytes() == b"photo!"
    assert store.file_path(cap, thumb=True).read_bytes() == b"T" * 10
    assert cap.bytes == 16
    got = store.get(cap.id)
    assert got == cap
    assert got.bbox == (0.1, 0.2, 0.3, 0.4)
    d = cap.to_dict()
    assert d["score"] == 0.123
    assert d["bbox"] == [0.1, 0.2, 0.3, 0.4]
    assert d["url"] == f"/captures/{cap.id}.jpg"
    assert d["thumb_url"] == f"/captures/{cap.id}/thumb.jpg"
    assert d["time"] == datetime.fromtimestamp(NOW).astimezone().isoformat(timespec="seconds")
    assert d["width"] == 640 and d["height"] == 480 and d["event_id"] == 7
    assert _add(store).to_dict()["bbox"] is None
    assert not [p for p in (store.file_path(cap).parent).iterdir() if p.name.startswith(".tmp")]


def test_get_unknown(store: CaptureStore) -> None:
    assert store.get(999) is None


def test_recent_ordering_and_paging(store: CaptureStore) -> None:
    caps = [_add(store, ts=NOW + i) for i in range(5)]
    ids = [c.id for c in reversed(caps)]
    assert [c.id for c in store.recent()] == ids
    assert [c.id for c in store.recent(limit=2)] == ids[:2]
    assert [c.id for c in store.recent(limit=2, before_id=ids[1])] == ids[2:4]
    assert store.recent(before_id=caps[0].id) == []


def test_next_event_id(tmp_path: Path) -> None:
    s = CaptureStore(tmp_path, 10_000_000)
    s.open()
    assert s.next_event_id() == 1
    assert s.next_event_id() == 2
    _add(s, event_id=10)
    assert s.next_event_id() == 11
    s.close()
    s2 = CaptureStore(tmp_path, 10_000_000)
    s2.open()
    assert s2.next_event_id() == 11
    s2.close()


def test_stats(store: CaptureStore) -> None:
    assert store.stats()["count"] == 0
    assert store.stats()["oldest"] is None
    _add(store, ts=YESTERDAY, event_id=1)
    _add(store, ts=NOW, event_id=2)
    _add(store, ts=NOW + 1, event_id=2)
    st = store.stats()
    assert st["count"] == 3
    assert st["events"] == 2
    assert st["bytes"] == 330
    assert st["max_bytes"] == 10_000_000
    assert st["today"] == 2
    assert st["oldest"] < st["newest"]


def test_retention_deletes_oldest(tmp_path: Path) -> None:
    s = CaptureStore(tmp_path, max_bytes=350)  # each capture is 110 bytes
    s.open()
    old = _add(s, ts=YESTERDAY)
    old_path = s.file_path(old)
    caps = [_add(s, ts=NOW + i) for i in range(3)]
    assert s.get(old.id) is None
    assert not old_path.exists()
    assert not old_path.parent.exists()
    assert s.get(caps[0].id) is not None
    caps.append(_add(s, ts=NOW + 10))
    assert s.get(caps[0].id) is None
    assert not s.file_path(caps[0], thumb=True).exists()
    st = s.stats()
    assert st["count"] == 3 and st["bytes"] <= 350
    s.close()


def test_retention_missing_file(tmp_path: Path) -> None:
    s = CaptureStore(tmp_path, max_bytes=250)
    s.open()
    first = _add(s, ts=NOW)
    os.unlink(s.file_path(first))
    assert s.get(first.id) is not None
    _add(s, ts=NOW + 1)
    _add(s, ts=NOW + 2)
    assert s.get(first.id) is None
    assert s.stats()["bytes"] <= 250
    s.close()


def test_failed_write_leaves_nothing(store: CaptureStore, monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:  # fail on the thumbnail
            raise OSError("disk full")
        real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    with pytest.raises(OSError):
        _add(store)
    monkeypatch.undo()
    assert store.stats()["count"] == 0
    root = store._root
    assert [
        p
        for p in root.rglob("*")
        if p.is_file() and p.name != "captures.db" and not p.name.startswith("captures.db-")
    ] == []
    assert _add(store).id >= 1


def test_concurrent_adds(store: CaptureStore) -> None:
    errors: list[BaseException] = []

    def worker(n: int) -> None:
        try:
            for i in range(50):
                _add(store, ts=NOW + n * 100 + i, event_id=n)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(n,)) for n in (1, 2)]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        store.recent(10)
        store.stats()
    for t in threads:
        t.join()
    assert errors == []
    assert store.stats()["count"] == 100
    assert len(store.recent(1000)) == 100
