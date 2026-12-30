"""On-disk store for motion-triggered photos: JPEG files plus a SQLite index."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import tempfile
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from feeder.vision.species import LEGACY_IDS, is_known

log = logging.getLogger(__name__)

_SCHEMA = """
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

_SCHEMA_VERSION = 4  # 3: species ids renamed to Latin (LEGACY_IDS); 4: favorite

_MIGRATION_1 = """
CREATE TABLE IF NOT EXISTS detections (
    id INTEGER PRIMARY KEY,
    capture_id INTEGER NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
    label TEXT NOT NULL,
    score REAL NOT NULL,
    x0 REAL,
    y0 REAL,
    x1 REAL,
    y1 REAL
);
CREATE INDEX IF NOT EXISTS idx_detections_label ON detections (label, capture_id);
CREATE INDEX IF NOT EXISTS idx_detections_capture ON detections (capture_id);
"""

_MIGRATION_2 = """
CREATE TABLE IF NOT EXISTS labels (
    id INTEGER PRIMARY KEY,
    capture_id INTEGER NOT NULL REFERENCES captures(id) ON DELETE CASCADE,
    species TEXT NOT NULL,
    x0 REAL,
    y0 REAL,
    x1 REAL,
    y1 REAL,
    author TEXT,
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_labels_species ON labels (species);
CREATE INDEX IF NOT EXISTS idx_labels_capture ON labels (capture_id);
"""

# A bird photo still to label: fewer species labels than "bird" detections, so a photo with
# two birds and one label is not done yet.
_UNLABELED_BIRD = (
    "(SELECT COUNT(*) FROM detections d WHERE d.capture_id = captures.id AND d.label = 'bird')"
    " > (SELECT COUNT(*) FROM labels l WHERE l.capture_id = captures.id)"
)

_CLEANUP = {
    "untagged": "NOT EXISTS (SELECT 1 FROM detections d WHERE d.capture_id = captures.id)",
    "nonbirds": "NOT EXISTS (SELECT 1 FROM detections d"
    " WHERE d.capture_id = captures.id AND d.label = 'bird')",
}

_COLUMNS = (
    "id, ts, event_id, path, thumb_path, score, bbox, width, height, bytes, analyzed, favorite"
)
# Kept by retention (until nothing else is left) and by cleanup.
_PRECIOUS = (
    "(favorite = 1 OR EXISTS (SELECT 1 FROM labels l WHERE l.capture_id = captures.id))"
)


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


@dataclass(frozen=True)
class StoredDetection:
    """One object detection attached to a capture (box normalised 0..1)."""

    label: str
    score: float
    box: tuple[float, float, float, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "score": round(self.score, 3),
            "box": [round(v, 4) for v in self.box],
        }


@dataclass(frozen=True)
class StoredLabel:
    """A species label drawn by a person on a photo (box normalised 0..1)."""

    species: str
    box: tuple[float, float, float, float]
    author: str | None
    ts: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "box": [round(v, 4) for v in self.box],
            "species": self.species,
            "author": self.author,
            "time": _iso(self.ts),
        }


@dataclass(frozen=True)
class Capture:
    """One stored photo with its thumbnail."""

    id: int
    ts: float
    event_id: int
    path: str
    thumb_path: str
    score: float
    bbox: tuple[float, float, float, float] | None
    width: int
    height: int
    bytes: int
    analyzed: bool = False
    favorite: bool = False
    detections: tuple[StoredDetection, ...] = field(default=())
    labels: tuple[StoredLabel, ...] = field(default=())

    @property
    def detected(self) -> list[str]:
        """Unique detected labels, best score first."""
        seen: dict[str, None] = {}
        for det in sorted(self.detections, key=lambda d: -d.score):
            seen.setdefault(det.label, None)
        return list(seen)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly dict with ts as ISO-8601 local time."""
        return {
            "id": self.id,
            "time": _iso(self.ts),
            "event_id": self.event_id,
            "score": round(self.score, 3),
            "bbox": list(self.bbox) if self.bbox is not None else None,
            "width": self.width,
            "height": self.height,
            "bytes": self.bytes,
            "url": f"/captures/{self.id}.jpg",
            "thumb_url": f"/captures/{self.id}/thumb.jpg",
            "analyzed": self.analyzed,
            "favorite": self.favorite,
            "detections": [d.to_dict() for d in self.detections],
            "labels": [lb.to_dict() for lb in self.labels],
        }


def _row_to_capture(row: tuple[Any, ...]) -> Capture:
    bbox = json.loads(row[6]) if row[6] else None
    return Capture(
        id=row[0],
        ts=row[1],
        event_id=row[2],
        path=row[3],
        thumb_path=row[4],
        score=row[5],
        bbox=tuple(bbox) if bbox is not None else None,  # type: ignore[arg-type]
        width=row[7],
        height=row[8],
        bytes=row[9],
        analyzed=bool(row[10]),
        favorite=bool(row[11]),
    )


def _field(obj: Any, name: str) -> Any:
    return obj[name] if isinstance(obj, dict) else getattr(obj, name)


def _migrate(db: sqlite3.Connection) -> None:
    """Bring the database up to _SCHEMA_VERSION in place; idempotent."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version >= _SCHEMA_VERSION:
        return
    db.execute("BEGIN")
    try:
        if version < 1:
            cols = {r[1] for r in db.execute("PRAGMA table_info(captures)")}
            if "analyzed" not in cols:
                db.execute("ALTER TABLE captures ADD COLUMN analyzed INTEGER NOT NULL DEFAULT 0")
            for stmt in _MIGRATION_1.split(";"):
                if stmt.strip():
                    db.execute(stmt)
        if version < 2:
            for stmt in _MIGRATION_2.split(";"):
                if stmt.strip():
                    db.execute(stmt)
        if version < 3:
            # labels saved with the first (English) species ids -> Latin ids
            db.executemany(
                "UPDATE labels SET species = ? WHERE species = ?",
                [(new, old) for old, new in LEGACY_IDS.items()],
            )
        if version < 4:
            cols = {r[1] for r in db.execute("PRAGMA table_info(captures)")}
            if "favorite" not in cols:
                db.execute("ALTER TABLE captures ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0")
        db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _write_atomic(path: Path, data: bytes) -> None:
    """Write data to path via a temp file in the same directory (no fsync, saves SD wear)."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class CaptureStore:
    """Photos on disk (one directory per local day) indexed in SQLite, with a size limit."""

    def __init__(self, root: Path, max_bytes: int) -> None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
            raise ValueError(f"max_bytes must be a positive integer, got {max_bytes!r}")
        self._root = Path(root)
        self._max_bytes = max_bytes
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._next_event = 1

    def open(self) -> None:
        """Create the root directory and database if needed; idempotent."""
        with self._lock:
            if self._db is not None:
                return
            self._root.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self._root / "captures.db", check_same_thread=False)
            try:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("PRAGMA synchronous=NORMAL")
                db.execute("PRAGMA foreign_keys=ON")
                db.executescript(_SCHEMA)
                db.commit()
                _migrate(db)
            except BaseException:
                db.close()
                raise
            self._db = db

    def close(self) -> None:
        """Close the database; idempotent."""
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            raise RuntimeError("CaptureStore is not open")
        return self._db

    def next_event_id(self) -> int:
        """Return an unused event id (1 + max in DB, never repeated within this process)."""
        with self._lock:
            row = self._conn().execute("SELECT MAX(event_id) FROM captures").fetchone()
            value = max((row[0] or 0) + 1, self._next_event)
            self._next_event = value + 1
            return value

    def add(
        self,
        photo: bytes,
        thumb: bytes,
        *,
        ts: float,
        event_id: int,
        score: float,
        bbox: tuple[float, float, float, float] | None,
        width: int,
        height: int,
    ) -> Capture:
        """Store a photo and thumbnail, index them, then enforce the size limit."""
        local = datetime.fromtimestamp(ts)
        day = local.strftime("%Y-%m-%d")
        stamp = local.strftime("%H%M%S") + f"-{local.microsecond // 1000:03d}"
        size = len(photo) + len(thumb)
        bbox_json = json.dumps(list(bbox)) if bbox is not None else None
        with self._lock:
            db = self._conn()
            written: list[Path] = []
            day_dir = self._root / day
            day_existed = day_dir.exists()
            try:
                cur = db.execute(
                    "INSERT INTO captures (ts, event_id, score, bbox, width, height, bytes)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (ts, event_id, score, bbox_json, width, height, size),
                )
                cid = int(cur.lastrowid or 0)
                base = f"{stamp}-e{event_id}-{cid}"
                rel, rel_thumb = f"{day}/{base}.jpg", f"{day}/{base}.thumb.jpg"
                day_dir.mkdir(parents=True, exist_ok=True)
                for rel_path, data in ((rel, photo), (rel_thumb, thumb)):
                    written.append(self._root / rel_path)
                    _write_atomic(self._root / rel_path, data)
                db.execute(
                    "UPDATE captures SET path = ?, thumb_path = ? WHERE id = ?",
                    (rel, rel_thumb, cid),
                )
                db.commit()
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    db.rollback()
                for p in written:
                    with contextlib.suppress(OSError):
                        p.unlink()
                if not day_existed:
                    with contextlib.suppress(OSError):
                        day_dir.rmdir()
                raise
            capture = Capture(cid, ts, event_id, rel, rel_thumb, score, bbox, width, height, size)
            self.enforce_retention()
            return capture

    def get(self, capture_id: int) -> Capture | None:
        """Return the capture with this id, or None."""
        with self._lock:
            db = self._conn()
            row = db.execute(
                f"SELECT {_COLUMNS} FROM captures WHERE id = ?", (capture_id,)
            ).fetchone()
            if not row:
                return None
            return self._with_children(db, [_row_to_capture(row)])[0]

    @staticmethod
    def _with_children(db: sqlite3.Connection, caps: list[Capture]) -> list[Capture]:
        """Attach detections and labels to captures (one query each, not one per capture)."""
        if not caps:
            return caps
        marks = ",".join("?" * len(caps))
        by_id: dict[int, list[StoredDetection]] = {}
        rows = db.execute(
            f"SELECT capture_id, label, score, x0, y0, x1, y1 FROM detections"
            f" WHERE capture_id IN ({marks}) ORDER BY capture_id, score DESC, id",
            [c.id for c in caps],
        )
        for cid, label, score, x0, y0, x1, y1 in rows:
            box = (x0 or 0.0, y0 or 0.0, x1 or 0.0, y1 or 0.0)
            by_id.setdefault(cid, []).append(StoredDetection(label, score, box))
        lab_by_id: dict[int, list[StoredLabel]] = {}
        rows = db.execute(
            f"SELECT capture_id, species, x0, y0, x1, y1, author, ts FROM labels"
            f" WHERE capture_id IN ({marks}) ORDER BY capture_id, id",
            [c.id for c in caps],
        )
        for cid, species, x0, y0, x1, y1, author, ts in rows:
            box = (x0 or 0.0, y0 or 0.0, x1 or 0.0, y1 or 0.0)
            lab_by_id.setdefault(cid, []).append(StoredLabel(species, box, author, ts))
        return [
            replace(
                c,
                detections=tuple(by_id.get(c.id, ())),
                labels=tuple(lab_by_id.get(c.id, ())),
            )
            for c in caps
        ]

    def set_labels(
        self, capture_id: int, labels: Iterable[dict[str, Any]], author: str | None
    ) -> None:
        """Replace all species labels of a capture; unknown id is ignored.

        Each item is {"box": [x0, y0, x1, y1] within 0..1, "species": known id};
        anything else raises ValueError and leaves the old labels untouched.
        """
        rows = []
        for item in labels:
            species = str(item["species"])
            if not is_known(species):
                raise ValueError(f"unknown species {species!r}")
            box = tuple(float(v) for v in item["box"])
            if len(box) != 4 or not all(0.0 <= v <= 1.0 for v in box):
                raise ValueError("box must be four numbers between 0 and 1")
            if box[2] <= box[0] or box[3] <= box[1]:
                raise ValueError("box must have x1 > x0 and y1 > y0")
            rows.append((species, *box))
        now = time.time()
        with self._lock:
            db = self._conn()
            try:
                if not db.execute("SELECT 1 FROM captures WHERE id = ?", (capture_id,)).fetchone():
                    return
                db.execute("DELETE FROM labels WHERE capture_id = ?", (capture_id,))
                db.executemany(
                    "INSERT INTO labels (capture_id, species, x0, y0, x1, y1, author, ts)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(capture_id, *r, author, now) for r in rows],
                )
                db.commit()
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    db.rollback()
                raise

    def label_summary(self) -> dict[str, Any]:
        """Labelled photos, label count per species, photos per species and bird photos still
        without labels (per-species dicts are ordered by count, most first)."""
        with self._lock:
            db = self._conn()
            labeled = db.execute("SELECT COUNT(DISTINCT capture_id) FROM labels").fetchone()[0]
            per = db.execute(
                "SELECT species, COUNT(*) AS n FROM labels"
                " GROUP BY species ORDER BY n DESC, species"
            ).fetchall()
            photos = db.execute(
                "SELECT species, COUNT(DISTINCT capture_id) AS n FROM labels"
                " GROUP BY species ORDER BY n DESC, species"
            ).fetchall()
            unlabeled = db.execute(
                f"SELECT COUNT(*) FROM captures WHERE {_UNLABELED_BIRD}"
            ).fetchone()[0]
        return {
            "labeled_captures": labeled,
            "per_species": {sp: n for sp, n in per},
            "photos_per_species": {sp: n for sp, n in photos},
            "unlabeled_birds": unlabeled,
        }

    def dataset_rows(self) -> list[tuple[Capture, StoredLabel]]:
        """Every label with its capture (without detections), oldest capture first."""
        with self._lock:
            db = self._conn()
            rows = db.execute(
                f"SELECT {_COLUMNS} FROM captures WHERE id IN (SELECT capture_id FROM labels)"
                " ORDER BY id"
            ).fetchall()
            caps = self._with_children(db, [_row_to_capture(r) for r in rows])
        return [(c, lb) for c in caps for lb in c.labels]

    def set_detections(self, capture_id: int, detections: Iterable[Any]) -> None:
        """Replace the detections of a capture and mark it analyzed; unknown id is ignored."""
        rows = []
        for det in detections:
            x0, y0, x1, y1 = (float(v) for v in _field(det, "box"))
            rows.append((str(_field(det, "label")), float(_field(det, "score")), x0, y0, x1, y1))
        with self._lock:
            db = self._conn()
            try:
                if not db.execute("SELECT 1 FROM captures WHERE id = ?", (capture_id,)).fetchone():
                    return
                db.execute("DELETE FROM detections WHERE capture_id = ?", (capture_id,))
                db.executemany(
                    "INSERT INTO detections (capture_id, label, score, x0, y0, x1, y1)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [(capture_id, *r) for r in rows],
                )
                db.execute("UPDATE captures SET analyzed = 1 WHERE id = ?", (capture_id,))
                db.commit()
            except BaseException:
                with contextlib.suppress(sqlite3.Error):
                    db.rollback()
                raise

    def pending_analysis(self, limit: int = 100) -> list[Capture]:
        """Captures not yet analyzed, newest first."""
        with self._lock:
            rows = (
                self._conn()
                .execute(
                    f"SELECT {_COLUMNS} FROM captures WHERE analyzed = 0 ORDER BY id DESC LIMIT ?",
                    (max(0, limit),),
                )
                .fetchall()
            )
        return [_row_to_capture(r) for r in rows]

    def label_counts(self) -> dict[str, int]:
        """Number of captures having each label."""
        with self._lock:
            rows = (
                self._conn()
                .execute(
                    "SELECT label, COUNT(DISTINCT capture_id) AS n FROM detections"
                    " GROUP BY label ORDER BY n DESC, label"
                )
                .fetchall()
            )
        return {label: n for label, n in rows}

    def file_path(self, capture: Capture, *, thumb: bool = False) -> Path:
        """Absolute path of the photo (or thumbnail); the file may no longer exist."""
        return self._root / (capture.thumb_path if thumb else capture.path)

    def recent(
        self,
        limit: int = 50,
        before_id: int | None = None,
        label: str | None = None,
        labels: Iterable[str] | None = None,
        unlabeled: bool = False,
        species: str | None = None,
        favorite: bool = False,
    ) -> list[Capture]:
        """Newest captures first; pass before_id to page backwards.

        label/labels restrict to captures with a detection of that label (any of them);
        an empty labels collection means no label filter. unlabeled keeps only captures with a
        "bird" detection and no species labels. species keeps only captures with a species
        label of that id. favorite keeps only photos marked as favourite ("best").
        """
        wanted = ([label] if label is not None else []) + list(labels or [])
        where: list[str] = []
        args: list[Any] = []
        if before_id is not None:
            where.append("id < ?")
            args.append(before_id)
        if wanted:
            marks = ",".join("?" * len(wanted))
            where.append(f"id IN (SELECT capture_id FROM detections WHERE label IN ({marks}))")
            args.extend(wanted)
        if unlabeled:
            where.append(_UNLABELED_BIRD)
        if species is not None:
            where.append("id IN (SELECT capture_id FROM labels WHERE species = ?)")
            args.append(species)
        if favorite:
            where.append("favorite = 1")
        sql = f"SELECT {_COLUMNS} FROM captures"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(0, limit))
        with self._lock:
            db = self._conn()
            rows = db.execute(sql, args).fetchall()
            return self._with_children(db, [_row_to_capture(r) for r in rows])

    def visits(self, since_ts: float, labels: Iterable[str]) -> list[tuple[int, float, int]]:
        """Motion events with a detection of any of labels since since_ts.

        Returns (event_id, first_ts, photos) ordered by first_ts: first_ts is the earliest
        labelled capture of the event, photos the number of its labelled captures.
        """
        wanted = list(dict.fromkeys(labels))
        if not wanted:
            return []
        marks = ",".join("?" * len(wanted))
        sql = (
            "SELECT c.event_id, MIN(c.ts) AS first_ts, COUNT(*) AS photos FROM captures c"
            " WHERE c.ts >= ? AND EXISTS (SELECT 1 FROM detections d"
            f" WHERE d.capture_id = c.id AND d.label IN ({marks}))"
            " GROUP BY c.event_id ORDER BY first_ts, c.event_id"
        )
        with self._lock:
            rows = self._conn().execute(sql, [since_ts, *wanted]).fetchall()
        return [(int(e), float(t), int(n)) for e, t, n in rows]

    def stats(self) -> dict[str, Any]:
        """Return counts, sizes and time range of stored captures."""
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        with self._lock:
            db = self._conn()
            count, events, total, oldest, newest = db.execute(
                "SELECT COUNT(*), COUNT(DISTINCT event_id), COALESCE(SUM(bytes), 0),"
                " MIN(ts), MAX(ts) FROM captures"
            ).fetchone()
            today = db.execute("SELECT COUNT(*) FROM captures WHERE ts >= ?", (midnight,))
            today_count = today.fetchone()[0]
            favorites = db.execute("SELECT COUNT(*) FROM captures WHERE favorite = 1").fetchone()[0]
            analyzed = db.execute("SELECT COUNT(*) FROM captures WHERE analyzed = 1").fetchone()[0]
            labels = self.label_counts()
        return {
            "count": count,
            "events": events,
            "bytes": total,
            "max_bytes": self._max_bytes,
            "oldest": _iso(oldest) if oldest is not None else None,
            "newest": _iso(newest) if newest is not None else None,
            "today": today_count,
            "analyzed": analyzed,
            "pending": count - analyzed,
            "favorites": favorites,
            "labels": labels,
        }

    def enforce_retention(self) -> int:
        """Delete the oldest captures until total bytes <= max_bytes; return number deleted."""
        with self._lock:
            db = self._conn()
            total = db.execute("SELECT COALESCE(SUM(bytes), 0) FROM captures").fetchone()[0]
            if total <= self._max_bytes:
                return 0
            victims: list[tuple[int, str, str]] = []
            chosen: set[int] = set()
            # "Nothing seen" captures first, then oldest ordinary ones; labelled and favourite
            # ones only as a last resort.
            ordinary = f"NOT {_PRECIOUS}"
            queries = (
                "SELECT id, path, thumb_path, bytes FROM captures WHERE analyzed = 1"
                " AND NOT EXISTS (SELECT 1 FROM detections d WHERE d.capture_id = captures.id)"
                f" AND {ordinary} ORDER BY ts, id",
                f"SELECT id, path, thumb_path, bytes FROM captures WHERE {ordinary}"
                " ORDER BY ts, id",
                "SELECT id, path, thumb_path, bytes FROM captures ORDER BY ts, id",
            )
            for query in queries:
                for cid, path, thumb_path, size in db.execute(query).fetchall():
                    if total <= self._max_bytes:
                        break
                    if cid in chosen:
                        continue
                    chosen.add(cid)
                    victims.append((cid, path, thumb_path))
                    total -= size
            self._remove(db, victims)
            return len(victims)

    def set_favorite(self, capture_id: int, favorite: bool) -> bool:
        """Mark or unmark a capture as favourite; False when there is no such id."""
        with self._lock:
            db = self._conn()
            cur = db.execute(
                "UPDATE captures SET favorite = ? WHERE id = ?", (int(bool(favorite)), capture_id)
            )
            db.commit()
            return cur.rowcount > 0

    def delete(self, capture_id: int) -> bool:
        """Delete one capture (files and index row); False when there is no such id."""
        with self._lock:
            db = self._conn()
            row = db.execute(
                "SELECT id, path, thumb_path FROM captures WHERE id = ?", (capture_id,)
            ).fetchone()
            if row is None:
                return False
            self._remove(db, [row])
            return True

    def cleanup(self, kind: str, *, dry_run: bool = False, batch: int = 200) -> tuple[int, int]:
        """Delete analyzed captures the detector found nothing interesting on.

        kind "untagged": no detection at all; "nonbirds": no "bird" detection. Captures not
        analyzed yet, captures with species labels and favourites are always kept. Returns
        (count, bytes) deleted, or that would be deleted with dry_run. Works in batches so the
        capture thread is not blocked for long."""
        if kind not in _CLEANUP:
            raise ValueError(f"unknown cleanup kind {kind!r}")
        where = f"analyzed = 1 AND {_CLEANUP[kind]} AND NOT {_PRECIOUS}"
        if dry_run:
            sql = f"SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM captures WHERE {where}"
            with self._lock:
                count, size = self._conn().execute(sql).fetchone()
            return int(count), int(size)
        count = size = 0
        while True:
            with self._lock:
                db = self._conn()
                rows = db.execute(
                    f"SELECT id, path, thumb_path, bytes FROM captures WHERE {where}"
                    " ORDER BY id LIMIT ?",
                    (max(1, batch),),
                ).fetchall()
                if not rows:
                    return count, size
                self._remove(db, [(r[0], r[1], r[2]) for r in rows])
            count += len(rows)
            size += sum(r[3] for r in rows)

    def _remove(self, db: sqlite3.Connection, victims: list[tuple[int, str, str]]) -> None:
        """Delete files and rows of (id, path, thumb_path); empty day directories go too."""
        dirs: set[Path] = set()
        for _, path, thumb_path in victims:
            for rel in (path, thumb_path):
                if not rel:
                    continue
                target = self._root / rel
                try:
                    target.unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    log.warning("could not delete %s", target, exc_info=True)
                dirs.add(target.parent)
        db.executemany("DELETE FROM captures WHERE id = ?", [(v[0],) for v in victims])
        db.commit()
        for d in dirs:
            if d != self._root:
                with contextlib.suppress(OSError):
                    d.rmdir()  # only succeeds when empty
