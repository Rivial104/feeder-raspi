"""On-disk store for motion-triggered photos: JPEG files plus a SQLite index."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sqlite3
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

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

_COLUMNS = "id, ts, event_id, path, thumb_path, score, bbox, width, height, bytes"


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")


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
    )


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
                db.executescript(_SCHEMA)
                db.commit()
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
            row = (
                self._conn()
                .execute(f"SELECT {_COLUMNS} FROM captures WHERE id = ?", (capture_id,))
                .fetchone()
            )
        return _row_to_capture(row) if row else None

    def file_path(self, capture: Capture, *, thumb: bool = False) -> Path:
        """Absolute path of the photo (or thumbnail); the file may no longer exist."""
        return self._root / (capture.thumb_path if thumb else capture.path)

    def recent(self, limit: int = 50, before_id: int | None = None) -> list[Capture]:
        """Newest captures first; pass before_id to page backwards."""
        sql = f"SELECT {_COLUMNS} FROM captures"
        args: list[Any] = []
        if before_id is not None:
            sql += " WHERE id < ?"
            args.append(before_id)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(max(0, limit))
        with self._lock:
            rows = self._conn().execute(sql, args).fetchall()
        return [_row_to_capture(r) for r in rows]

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
        return {
            "count": count,
            "events": events,
            "bytes": total,
            "max_bytes": self._max_bytes,
            "oldest": _iso(oldest) if oldest is not None else None,
            "newest": _iso(newest) if newest is not None else None,
            "today": today_count,
        }

    def enforce_retention(self) -> int:
        """Delete the oldest captures until total bytes <= max_bytes; return number deleted."""
        with self._lock:
            db = self._conn()
            total = db.execute("SELECT COALESCE(SUM(bytes), 0) FROM captures").fetchone()[0]
            if total <= self._max_bytes:
                return 0
            victims: list[tuple[int, str, str]] = []
            cursor = db.execute("SELECT id, path, thumb_path, bytes FROM captures ORDER BY ts, id")
            for cid, path, thumb_path, size in cursor:
                if total <= self._max_bytes:
                    break
                victims.append((cid, path, thumb_path))
                total -= size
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
            return len(victims)
