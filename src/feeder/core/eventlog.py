"""Ring buffer of log entries, also usable as a logging handler."""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from feeder.core.events import EventBus, Topic

LEVELS: dict[str, int] = {"debug": 10, "info": 20, "warn": 30, "error": 40}


@dataclass(frozen=True)
class LogEntry:
    """One log line shown in the UI."""

    ts: float
    level: str
    source: str
    message: str
    actor: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly dict with ts as ISO-8601 local time."""
        data = asdict(self)
        data["ts"] = datetime.fromtimestamp(self.ts).astimezone().isoformat()
        return data


def _level_name(levelno: int) -> str:
    if levelno >= logging.ERROR:
        return "error"
    if levelno >= logging.WARNING:
        return "warn"
    if levelno >= logging.INFO:
        return "info"
    return "debug"


class _EventLogHandler(logging.Handler):
    """Feeds logging records into an EventLog."""

    def __init__(self, event_log: EventLog, level: int) -> None:
        super().__init__(level)
        self._event_log = event_log
        self._local = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(self._local, "busy", False):
            return
        self._local.busy = True
        try:
            source = record.name.removeprefix("feeder.")
            self._event_log.add(_level_name(record.levelno), source, record.getMessage())
        except Exception:
            self.handleError(record)
        finally:
            self._local.busy = False


class EventLog:
    """Thread-safe bounded log; entries are also published on Topic.LOG."""

    def __init__(self, bus: EventBus | None = None, capacity: int = 1000) -> None:
        self._bus = bus
        self._entries: deque[LogEntry] = deque(maxlen=capacity)
        self._lock = threading.Lock()

    def add(self, level: str, source: str, message: str, actor: str | None = None) -> LogEntry:
        """Store an entry and publish it on the bus."""
        entry = LogEntry(time.time(), level, source, message, actor)
        with self._lock:
            self._entries.append(entry)
        if self._bus is not None:
            self._bus.publish(Topic.LOG, entry)
        return entry

    def info(self, source: str, message: str, actor: str | None = None) -> LogEntry:
        return self.add("info", source, message, actor)

    def warn(self, source: str, message: str, actor: str | None = None) -> LogEntry:
        return self.add("warn", source, message, actor)

    def error(self, source: str, message: str, actor: str | None = None) -> LogEntry:
        return self.add("error", source, message, actor)

    def recent(self, limit: int = 100, min_level: str | None = None) -> list[LogEntry]:
        """Return the last `limit` matching entries, oldest first."""
        with self._lock:
            entries = list(self._entries)
        if min_level is not None:
            floor = LEVELS[min_level]
            entries = [e for e in entries if LEVELS.get(e.level, 0) >= floor]
        if limit <= 0:
            return []
        return entries[-limit:]

    def logging_handler(self, min_level: int = logging.INFO) -> logging.Handler:
        """Return a handler that records log records as entries."""
        return _EventLogHandler(self, min_level)
