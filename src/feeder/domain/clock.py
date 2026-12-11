"""Time sources: the real system clock and a controllable fake for tests."""

from __future__ import annotations

import datetime
import logging
import subprocess
import time
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path

log = logging.getLogger(__name__)

_DEFAULT_MARKER = Path("/run/systemd/timesync/synchronized")
_DEFAULT_COMMAND = ("timedatectl", "show", "-p", "NTPSynchronized", "--value")


class Clock(ABC):
    """Source of local wall time, monotonic time and NTP sync state."""

    @abstractmethod
    def now(self) -> datetime.datetime:
        """Naive local time (the STM receives local time including DST)."""

    @abstractmethod
    def monotonic(self) -> float:
        """Monotonic seconds."""

    @abstractmethod
    def is_synchronized(self) -> bool:
        """True if the system clock is synchronized with NTP."""


class SystemClock(Clock):
    """Real clock; NTP state comes from systemd (result cached)."""

    def __init__(
        self,
        require_sync: bool = True,
        cache_seconds: float = 30.0,
        *,
        marker_path: Path = _DEFAULT_MARKER,
        command: Sequence[str] = _DEFAULT_COMMAND,
    ) -> None:
        self._require_sync = require_sync
        self._cache_seconds = cache_seconds
        self._marker_path = Path(marker_path)
        self._command = tuple(command)
        self._cached: bool | None = None
        self._cached_at = 0.0

    def now(self) -> datetime.datetime:
        return datetime.datetime.now()

    def monotonic(self) -> float:
        return time.monotonic()

    def is_synchronized(self) -> bool:
        if not self._require_sync:
            return True
        mono = self.monotonic()
        if self._cached is not None and mono - self._cached_at < self._cache_seconds:
            return self._cached
        self._cached = self._probe()
        self._cached_at = mono
        return self._cached

    def _probe(self) -> bool:
        try:
            if self._marker_path.exists():
                return True
        except OSError:
            pass
        try:
            result = subprocess.run(
                self._command,
                capture_output=True,
                text=True,
                timeout=2,
                check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log.debug("NTP sync check failed: %s", exc)
            return False
        return result.stdout.strip().lower() == "yes"


class FakeClock(Clock):
    """Controllable clock for tests."""

    def __init__(self, now: datetime.datetime | None = None, synchronized: bool = True) -> None:
        self._now = now if now is not None else datetime.datetime(2025, 1, 1, 12, 0, 0)
        self._mono = 1000.0
        self.synchronized = synchronized

    def now(self) -> datetime.datetime:
        return self._now

    def monotonic(self) -> float:
        return self._mono

    def is_synchronized(self) -> bool:
        return self.synchronized

    def advance(self, seconds: float) -> None:
        """Move wall and monotonic time forward."""
        self._now += datetime.timedelta(seconds=seconds)
        self._mono += seconds

    def set(self, now: datetime.datetime) -> None:
        """Set wall time only (simulates a clock jump)."""
        self._now = now
