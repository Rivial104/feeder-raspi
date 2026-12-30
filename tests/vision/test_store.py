"""Tests for the capture store."""

from __future__ import annotations

import os
import re
import sqlite3
import threading
from dataclasses import dataclass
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


# --- detections / schema migration ---------------------------------------------------

OLD_SCHEMA = """
CREATE TABLE IF NOT EXISTS captures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    event_id INTEGER NOT NULL,
    path TEXT NOT NULL DEFAULT '',
    thumb_path TEXT NOT NULL DEFAULT '',
    score REAL NOT NULL,
    bbox TEXT,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    bytes INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_captures_ts ON captures (ts);
CREATE INDEX IF NOT EXISTS idx_captures_event ON captures (event_id);
"""


@dataclass(frozen=True)
class Det:
    label: str
    class_id: int
    score: float
    box: tuple[float, float, float, float] = (0.1, 0.2, 0.3, 0.4)


def _det_count(s: CaptureStore) -> int:
    return s._conn().execute("SELECT COUNT(*) FROM detections").fetchone()[0]


def test_migration_from_version_0(tmp_path: Path) -> None:
    root = tmp_path / "data"
    (root / "2024-01-01").mkdir(parents=True)
    paths = []
    db = sqlite3.connect(root / "captures.db")
    db.executescript(OLD_SCHEMA)
    for i in (1, 2):
        rel, thumb = f"2024-01-01/a{i}.jpg", f"2024-01-01/a{i}.thumb.jpg"
        (root / rel).write_bytes(b"P" * 100)
        (root / thumb).write_bytes(b"T" * 10)
        paths.append(rel)
        db.execute(
            "INSERT INTO captures (ts, event_id, path, thumb_path, score, bbox, width, height,"
            " bytes) VALUES (?, ?, ?, ?, 0.5, '[0.1, 0.2, 0.3, 0.4]', 640, 480, 110)",
            (NOW + i, i, rel, thumb),
        )
    db.commit()
    assert db.execute("PRAGMA user_version").fetchone()[0] == 0
    db.close()

    s = CaptureStore(root, 10_000_000)
    s.open()
    caps = s.recent()
    assert [c.id for c in caps] == [2, 1]
    assert all(not c.analyzed and not c.favorite and c.detections == () for c in caps)
    assert caps[1].bbox == (0.1, 0.2, 0.3, 0.4) and caps[1].path == paths[0]
    assert s.file_path(caps[1]).read_bytes() == b"P" * 100
    assert s._conn().execute("PRAGMA user_version").fetchone()[0] == 4
    assert s._conn().execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert [c.id for c in s.pending_analysis()] == [2, 1]
    s.set_detections(1, [Det("bird", 14, 0.9)])
    s.close()

    s2 = CaptureStore(root, 10_000_000)  # reopening is a no-op
    s2.open()
    assert s2._conn().execute("PRAGMA user_version").fetchone()[0] == 4
    assert s2.stats()["count"] == 2
    assert s2.get(1).detected == ["bird"]
    s2.close()


def test_fresh_schema_matches_migrated(tmp_path: Path) -> None:
    s = CaptureStore(tmp_path / "x", 1000)
    s.open()
    cols = {r[1] for r in s._conn().execute("PRAGMA table_info(captures)")}
    assert {"analyzed", "favorite"} <= cols
    idx = {r[1] for r in s._conn().execute("PRAGMA index_list(detections)")}
    assert {"idx_detections_label", "idx_detections_capture"} <= idx
    assert s._conn().execute("PRAGMA user_version").fetchone()[0] == 4
    s.close()


def test_set_detections_objects_dicts_and_replace(store: CaptureStore) -> None:
    cap = _add(store)
    assert store.get(cap.id).analyzed is False
    store.set_detections(cap.id, [Det("bird", 14, 0.9), Det("cat", 15, 0.4)])
    got = store.get(cap.id)
    assert got.analyzed is True
    assert [(d.label, d.score, d.box) for d in got.detections] == [
        ("bird", 0.9, (0.1, 0.2, 0.3, 0.4)),
        ("cat", 0.4, (0.1, 0.2, 0.3, 0.4)),
    ]
    store.set_detections(cap.id, [{"label": "dog", "score": 0.7, "box": (0, 0, 1, 1)}])
    got = store.get(cap.id)
    assert [d.label for d in got.detections] == ["dog"]
    assert got.detections[0].box == (0.0, 0.0, 1.0, 1.0)
    store.set_detections(cap.id, [])
    got = store.get(cap.id)
    assert got.analyzed is True and got.detections == ()
    store.set_detections(9999, [Det("bird", 14, 0.9)])  # unknown id: no effect
    assert _det_count(store) == 0
    assert store.stats()["count"] == 1


def test_to_dict_new_keys_and_labels_order(store: CaptureStore) -> None:
    cap = _add(store)
    assert cap.to_dict()["analyzed"] is False and cap.to_dict()["detections"] == []
    store.set_detections(
        cap.id,
        [
            Det("cat", 1, 0.5),
            Det("bird", 2, 0.91234, (0.123456, 0.2, 0.3, 0.4)),
            Det("cat", 1, 0.3),
            Det("squirrel", 3, 0.2),
        ],
    )
    got = store.get(cap.id)
    assert got.detected == ["bird", "cat", "squirrel"]
    d = got.to_dict()
    assert d["analyzed"] is True
    assert d["detections"][0] == {"label": "bird", "score": 0.912, "box": [0.1235, 0.2, 0.3, 0.4]}
    assert len(d["detections"]) == 4


def test_recent_label_filters_and_paging(store: CaptureStore) -> None:
    caps = [_add(store, ts=NOW + i) for i in range(6)]
    store.set_detections(caps[0].id, [Det("bird", 1, 0.9)])
    store.set_detections(caps[1].id, [Det("cat", 2, 0.9)])
    store.set_detections(caps[2].id, [Det("bird", 1, 0.8), Det("cat", 2, 0.7)])
    store.set_detections(caps[3].id, [])
    store.set_detections(caps[4].id, [Det("bird", 1, 0.6)])
    ids = [c.id for c in caps]
    assert [c.id for c in store.recent(label="bird")] == [ids[4], ids[2], ids[0]]
    assert [c.id for c in store.recent(labels=["cat"])] == [ids[2], ids[1]]
    assert [c.id for c in store.recent(labels=["cat", "bird"])] == [ids[4], ids[2], ids[1], ids[0]]
    assert [c.id for c in store.recent(label="bird", labels=["cat"])] == [
        ids[4],
        ids[2],
        ids[1],
        ids[0],
    ]
    assert [c.id for c in store.recent(label="bird", limit=2)] == [ids[4], ids[2]]
    assert [c.id for c in store.recent(label="bird", limit=2, before_id=ids[2])] == [ids[0]]
    assert store.recent(label="nothing") == []
    both = store.recent(label="bird")[1]
    assert both.detected == ["bird", "cat"]  # detections loaded in full
    assert len(store.recent(limit=100)) == 6


def test_pending_analysis(store: CaptureStore) -> None:
    caps = [_add(store, ts=NOW + i) for i in range(4)]
    store.set_detections(caps[1].id, [])
    assert [c.id for c in store.pending_analysis()] == [caps[3].id, caps[2].id, caps[0].id]
    assert [c.id for c in store.pending_analysis(limit=1)] == [caps[3].id]


def test_label_counts_and_stats(store: CaptureStore) -> None:
    a, b, c = (_add(store, ts=NOW + i) for i in range(3))
    store.set_detections(a.id, [Det("bird", 1, 0.9), Det("bird", 1, 0.5)])
    store.set_detections(b.id, [Det("bird", 1, 0.9), Det("cat", 2, 0.5)])
    assert store.label_counts() == {"bird": 2, "cat": 1}
    st = store.stats()
    assert st["analyzed"] == 2 and st["pending"] == 1 and st["labels"] == {"bird": 2, "cat": 1}
    assert c.id in [x.id for x in store.pending_analysis()]


def test_retention_prefers_analyzed_empty(tmp_path: Path) -> None:
    s = CaptureStore(tmp_path, max_bytes=330)  # 110 bytes each
    s.open()
    bird_old = _add(s, ts=NOW)
    s.set_detections(bird_old.id, [Det("bird", 1, 0.9)])
    unseen = _add(s, ts=NOW + 1)
    pending = _add(s, ts=NOW + 2)
    empty_new = _add(s, ts=NOW + 3)  # exceeds limit; nothing analyzed yet -> oldest goes
    assert s.get(bird_old.id) is None
    s.set_detections(unseen.id, [])
    s.set_detections(empty_new.id, [])
    newest = _add(s, ts=NOW + 4)
    assert s.get(unseen.id) is None  # oldest analyzed-empty goes first
    assert s.get(pending.id) is not None and s.get(empty_new.id) is not None
    assert s.get(newest.id) is not None
    s.close()


def test_retention_empty_newer_before_older_bird(tmp_path: Path) -> None:
    s = CaptureStore(tmp_path, max_bytes=10_000)
    s.open()
    bird = _add(s, ts=NOW)
    s.set_detections(bird.id, [Det("bird", 1, 0.9)])
    empty = _add(s, ts=NOW + 5)
    s.set_detections(empty.id, [])
    plain = _add(s, ts=NOW + 6)
    s._max_bytes = 220
    assert s.enforce_retention() == 1
    assert s.get(empty.id) is None
    assert s.get(bird.id) is not None and s.get(plain.id) is not None
    s.close()


def test_cascade_delete_removes_detections(tmp_path: Path) -> None:
    s = CaptureStore(tmp_path, max_bytes=250)
    s.open()
    a = _add(s, ts=NOW)
    s.set_detections(a.id, [Det("bird", 1, 0.9), Det("cat", 2, 0.5)])
    assert _det_count(s) == 2
    _add(s, ts=NOW + 1)
    _add(s, ts=NOW + 2)
    assert s.get(a.id) is None
    assert _det_count(s) == 0
    s.close()


def test_concurrent_set_detections_and_add(store: CaptureStore) -> None:
    errors: list[BaseException] = []
    first = _add(store)
    done = threading.Event()

    def adder() -> None:
        try:
            for i in range(60):
                _add(store, ts=NOW + 1 + i, event_id=2)
        except BaseException as exc:
            errors.append(exc)
        finally:
            done.set()

    def detector() -> None:
        try:
            while not done.is_set():
                for cap in store.pending_analysis(20):
                    store.set_detections(cap.id, [Det("bird", 1, 0.5)])
                store.set_detections(first.id, [Det("cat", 2, 0.5)])
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=adder), threading.Thread(target=detector)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    for cap in store.pending_analysis(1000):
        store.set_detections(cap.id, [Det("bird", 1, 0.5)])
    assert store.stats()["count"] == 61
    assert store.stats()["pending"] == 0
    assert store.label_counts()["bird"] == 60


def _tag(s: CaptureStore, cap, *labels: str) -> None:
    s.set_detections(cap.id, [{"label": lb, "score": 0.9, "box": (0, 0, 1, 1)} for lb in labels])


def test_visits_groups_by_event_with_first_labelled_ts(store: CaptureStore) -> None:
    unlabelled = _add(store, ts=NOW - 50, event_id=1)
    _tag(store, unlabelled, "cat")
    _tag(store, _add(store, ts=NOW - 40, event_id=1), "bird")
    _tag(store, _add(store, ts=NOW - 30, event_id=1), "bird", "cat")
    _tag(store, _add(store, ts=NOW - 20, event_id=2), "cat")  # no bird
    _tag(store, _add(store, ts=NOW - 100, event_id=3), "bird")
    _add(store, ts=NOW - 10, event_id=4)  # not analysed
    assert store.visits(0, ["bird"]) == [(3, NOW - 100, 1), (1, NOW - 40, 2)]
    assert store.visits(0, ["cat", "dog"]) == [(1, NOW - 50, 2), (2, NOW - 20, 1)]
    assert store.visits(0, []) == []


def test_visits_since_filter(store: CaptureStore) -> None:
    _tag(store, _add(store, ts=YESTERDAY, event_id=1), "bird")
    _tag(store, _add(store, ts=NOW, event_id=2), "bird")
    assert store.visits(NOW - 10, ["bird"]) == [(2, NOW, 1)]
    assert [v[0] for v in store.visits(YESTERDAY, ["bird"])] == [1, 2]


# --- species labels ----------------------------------------------------------------------

BOX = [0.1, 0.2, 0.5, 0.6]


def _bird(s: CaptureStore, ts: float = NOW, **kw):
    cap = _add(s, ts=ts, **kw)
    s.set_detections(cap.id, [Det("bird", 14, 0.9)])
    return cap


def test_migration_v1_to_v2_keeps_data(tmp_path: Path) -> None:
    root = tmp_path / "data"
    s = CaptureStore(root, 10_000_000)
    s.open()
    cap = _bird(s)
    s.close()
    db = sqlite3.connect(root / "captures.db")  # downgrade to what the v1 code produced
    db.executescript("DROP TABLE labels; PRAGMA user_version = 1;")
    db.close()

    s = CaptureStore(root, 10_000_000)
    s.open()
    assert s._conn().execute("PRAGMA user_version").fetchone()[0] == 4
    got = s.get(cap.id)
    assert got is not None and got.detected == ["bird"] and got.labels == ()
    idx = {r[1] for r in s._conn().execute("PRAGMA index_list(labels)")}
    assert {"idx_labels_species", "idx_labels_capture"} <= idx
    s.set_labels(cap.id, [{"box": BOX, "species": "parus_major"}], "bob")
    assert s.get(cap.id).labels[0].species == "parus_major"
    s.close()


def test_set_labels_replace_and_to_dict(store: CaptureStore) -> None:
    cap = _bird(store)
    other = _bird(store, ts=NOW + 1)
    store.set_labels(
        cap.id,
        [
            {"box": BOX, "species": "parus_major"},
            {"box": [0, 0, 1, 1], "species": "erithacus_rubecula"},
        ],
        "alice",
    )
    store.set_labels(other.id, [{"box": BOX, "species": "garrulus_glandarius"}], None)
    got = store.get(cap.id)
    assert [(lb.species, lb.author) for lb in got.labels] == [
        ("parus_major", "alice"),
        ("erithacus_rubecula", "alice"),
    ]
    d = got.to_dict()["labels"][0]
    assert d["box"] == BOX and d["species"] == "parus_major" and d["author"] == "alice"
    assert datetime.fromisoformat(d["time"])
    store.set_labels(cap.id, [{"box": BOX, "species": "pica_pica"}], "bob")
    assert [lb.species for lb in store.get(cap.id).labels] == ["pica_pica"]
    assert [lb.species for lb in store.get(other.id).labels] == ["garrulus_glandarius"]
    store.set_labels(cap.id, [], "bob")
    assert store.get(cap.id).labels == ()
    store.set_labels(
        9999, [{"box": BOX, "species": "garrulus_glandarius"}], None
    )  # unknown id ignored


@pytest.mark.parametrize(
    "item",
    [
        {"box": BOX, "species": "dodo"},
        {"box": [0.1, 0.2, 0.5], "species": "garrulus_glandarius"},
        {"box": [-0.1, 0.2, 0.5, 0.6], "species": "garrulus_glandarius"},
        {"box": [0.1, 0.2, 1.5, 0.6], "species": "garrulus_glandarius"},
        {"box": [0.5, 0.2, 0.5, 0.6], "species": "garrulus_glandarius"},
        {"box": [0.1, 0.6, 0.5, 0.2], "species": "garrulus_glandarius"},
    ],
)
def test_set_labels_validation_keeps_old(store: CaptureStore, item: dict) -> None:
    cap = _bird(store)
    store.set_labels(cap.id, [{"box": BOX, "species": "garrulus_glandarius"}], None)
    with pytest.raises(ValueError):
        store.set_labels(cap.id, [item], None)
    assert [lb.species for lb in store.get(cap.id).labels] == ["garrulus_glandarius"]


def test_recent_unlabeled_and_summary(store: CaptureStore) -> None:
    a, b, c = _bird(store), _bird(store, ts=NOW + 1), _bird(store, ts=NOW + 2)
    cat = _add(store, ts=NOW + 3)
    store.set_detections(cat.id, [Det("cat", 15, 0.9)])
    _add(store, ts=NOW + 4)  # not analysed
    store.set_labels(
        b.id,
        [
            {"box": BOX, "species": "garrulus_glandarius"},
            {"box": BOX, "species": "garrulus_glandarius"},
        ],
        "x",
    )
    store.set_labels(a.id, [{"box": BOX, "species": "erithacus_rubecula"}], "x")
    assert [x.id for x in store.recent(10, unlabeled=True)] == [c.id]
    assert store.recent(10, before_id=c.id, unlabeled=True) == []
    assert store.label_summary() == {
        "labeled_captures": 2,
        "per_species": {"garrulus_glandarius": 2, "erithacus_rubecula": 1},
        "photos_per_species": {"erithacus_rubecula": 1, "garrulus_glandarius": 1},
        "unlabeled_birds": 1,
    }
    assert [x.id for x in store.recent(10, species="garrulus_glandarius")] == [b.id]
    assert [x.id for x in store.recent(10, species="erithacus_rubecula")] == [a.id]
    assert store.recent(10, before_id=a.id, species="erithacus_rubecula") == []
    assert store.recent(10, species="parus_major") == []
    rows = store.dataset_rows()
    assert [(cap.id, lb.species) for cap, lb in rows] == [
        (a.id, "erithacus_rubecula"),
        (b.id, "garrulus_glandarius"),
        (b.id, "garrulus_glandarius"),
    ]


def test_partly_labelled_photo_is_still_unlabeled(store: CaptureStore) -> None:
    cap = _add(store)
    store.set_detections(
        cap.id,
        [Det("bird", 14, 0.9, (0.1, 0.1, 0.3, 0.3)), Det("bird", 14, 0.8, (0.6, 0.6, 0.9, 0.9))],
    )
    store.set_labels(cap.id, [{"box": [0.1, 0.1, 0.3, 0.3], "species": "parus_major"}], "x")
    assert [x.id for x in store.recent(10, unlabeled=True)] == [cap.id]
    assert store.label_summary()["unlabeled_birds"] == 1
    store.set_labels(
        cap.id,
        [
            {"box": [0.1, 0.1, 0.3, 0.3], "species": "parus_major"},
            {"box": [0.6, 0.6, 0.9, 0.9], "species": "cyanistes_caeruleus"},
        ],
        "x",
    )
    assert store.recent(10, unlabeled=True) == []
    assert store.label_summary()["unlabeled_birds"] == 0


def test_retention_keeps_labelled(tmp_path: Path) -> None:
    s = CaptureStore(tmp_path, max_bytes=10_000)
    s.open()
    labelled = _bird(s, ts=NOW)
    s.set_labels(labelled.id, [{"box": BOX, "species": "garrulus_glandarius"}], None)
    empty = _add(s, ts=NOW + 1)
    s.set_detections(empty.id, [])
    unl_old = _bird(s, ts=NOW + 2)
    unl_new = _bird(s, ts=NOW + 3)
    s._max_bytes = 330
    assert s.enforce_retention() == 1 and s.get(empty.id) is None
    s._max_bytes = 220
    assert s.enforce_retention() == 1 and s.get(unl_old.id) is None
    s._max_bytes = 110
    assert s.enforce_retention() == 1 and s.get(unl_new.id) is None
    assert s.get(labelled.id) is not None
    s._max_bytes = 50
    assert s.enforce_retention() == 1 and s.get(labelled.id) is None  # last resort
    assert s.label_summary()["per_species"] == {}  # cascade
    s.close()


def test_migration_v2_renames_legacy_species_ids(tmp_path: Path) -> None:
    s = CaptureStore(tmp_path, max_bytes=10**8)
    s.open()
    cap = _add(s, ts=1_000.0)
    s.set_labels(cap.id, [{"box": BOX, "species": "parus_major"}], "ann")
    db = s._conn()
    db.execute("UPDATE labels SET species = 'great_tit'")  # as saved by the English list
    db.execute("PRAGMA user_version = 2")
    db.commit()
    s.close()
    s = CaptureStore(tmp_path, max_bytes=10**8)
    s.open()
    assert s._conn().execute("PRAGMA user_version").fetchone()[0] == 4
    assert [lb.species for lb in s.get(cap.id).labels] == ["parus_major"]
    s.close()


def test_delete_removes_files_row_and_detections(store: CaptureStore, tmp_path: Path) -> None:
    keep = _add(store, ts=NOW)
    gone = _add(store, ts=NOW + 1)
    store.set_detections(gone.id, [Det("bench", 1, 0.9)])
    photo, thumb = store.file_path(gone), store.file_path(gone, thumb=True)
    assert store.delete(gone.id) is True
    assert store.get(gone.id) is None
    assert not photo.exists() and not thumb.exists()
    assert _det_count(store) == 0
    assert store.get(keep.id) is not None and store.file_path(keep).exists()
    assert store.delete(gone.id) is False


def test_cleanup_kinds_and_batches(store: CaptureStore) -> None:
    caps = [_add(store, ts=NOW + i) for i in range(6)]
    store.set_detections(caps[0].id, [Det("bird", 1, 0.9)])
    store.set_detections(caps[1].id, [Det("bench", 1, 0.9)])
    for c in caps[2:5]:
        store.set_detections(c.id, [])
    # caps[5] not analyzed yet
    assert store.cleanup("untagged", dry_run=True)[0] == 3
    assert store.cleanup("nonbirds", dry_run=True)[0] == 4
    assert store.get(caps[2].id) is not None  # dry run deleted nothing
    count, size = store.cleanup("untagged", batch=2)
    assert count == 3 and size == 3 * caps[2].bytes
    assert store.cleanup("nonbirds")[0] == 1
    assert sorted(c.id for c in store.recent(50)) == [caps[0].id, caps[5].id]
    with pytest.raises(ValueError):
        store.cleanup("everything")


def test_favorite_flag_filter_and_stats(store: CaptureStore) -> None:
    a, b, c = (_add(store, ts=NOW + i) for i in range(3))
    assert store.set_favorite(b.id, True) is True
    assert store.set_favorite(999, True) is False
    assert store.get(b.id).favorite is True and store.get(a.id).favorite is False
    assert store.get(b.id).to_dict()["favorite"] is True
    assert [x.id for x in store.recent(favorite=True)] == [b.id]
    assert store.stats()["favorites"] == 1
    store.set_favorite(b.id, False)
    assert store.recent(favorite=True) == [] and store.stats()["favorites"] == 0
    assert [x.id for x in store.recent()] == [c.id, b.id, a.id]


def test_cleanup_and_retention_keep_favorites(tmp_path: Path) -> None:
    s = CaptureStore(tmp_path, max_bytes=10_000)
    s.open()
    caps = [_add(s, ts=NOW + i) for i in range(3)]
    for cap in caps:
        s.set_detections(cap.id, [])
    s.set_favorite(caps[0].id, True)
    assert s.cleanup("untagged")[0] == 2
    assert [x.id for x in s.recent()] == [caps[0].id]
    s.close()

    s = CaptureStore(tmp_path / "r", max_bytes=250)  # room for two photos of 110 bytes
    s.open()
    old = _add(s, ts=NOW)
    s.set_favorite(old.id, True)
    _add(s, ts=NOW + 1)
    newest = _add(s, ts=NOW + 2)
    assert {x.id for x in s.recent()} == {old.id, newest.id}  # the oldest survives: favourite
    s.close()
