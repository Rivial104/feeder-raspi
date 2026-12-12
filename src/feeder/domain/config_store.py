"""Persistent feeder configuration (feed times and feeding sequences per portion)."""

from __future__ import annotations

import contextlib
import datetime
import json
import logging
import math
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from feeder.core.events import EventBus, Topic

log = logging.getLogger(__name__)

_HHMM = re.compile(r"^(\d{1,2}):(\d{2})$")
_MAX_REVOLUTION = 10  # STM: whole number of feeding sequences, 1-10
_FEED_SLOTS = 3


class ConfigError(ValueError):
    """Raised for invalid configuration values or files."""


def parse_hhmm(text: str) -> datetime.time:
    """Parse "H:MM" or "HH:MM" into a time of day."""
    if not isinstance(text, str):
        raise ConfigError(f"time must be a string, got {type(text).__name__}")
    match = _HHMM.match(text.strip())
    if match is None:
        raise ConfigError(f"invalid time {text!r}, expected HH:MM")
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        raise ConfigError(f"time out of range: {text!r}")
    return datetime.time(hour, minute)


@dataclass(frozen=True)
class FeederConfig:
    """Validated feeder settings."""

    feed_times: tuple[datetime.time, datetime.time, datetime.time]
    revolution: float

    def __post_init__(self) -> None:
        times = self.feed_times
        if not isinstance(times, (tuple, list)) or len(times) != _FEED_SLOTS:
            raise ConfigError(f"exactly {_FEED_SLOTS} feed times required")
        for t in times:
            if not isinstance(t, datetime.time):
                raise ConfigError(f"feed time must be datetime.time, got {t!r}")
            if t.second != 0 or t.microsecond != 0:
                raise ConfigError(f"feed time {t} must have minute resolution")
        rev = self.revolution
        if isinstance(rev, bool) or not isinstance(rev, (int, float)):
            raise ConfigError(f"revolution must be a number, got {rev!r}")
        if not math.isfinite(rev) or rev != int(rev) or not 1 <= rev <= _MAX_REVOLUTION:
            raise ConfigError(f"revolution must be a whole number 1-{_MAX_REVOLUTION}, got {rev!r}")
        if not isinstance(times, tuple):
            object.__setattr__(self, "feed_times", tuple(times))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation."""
        return {
            "feed_times": [t.strftime("%H:%M") for t in self.feed_times],
            "revolution": self.revolution,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FeederConfig:
        """Build a config from a dict; raise ConfigError on malformed input."""
        if not isinstance(data, dict):
            raise ConfigError("config must be an object")
        try:
            raw_times = data["feed_times"]
            revolution = data["revolution"]
        except KeyError as exc:
            raise ConfigError(f"missing key {exc.args[0]!r}") from None
        if not isinstance(raw_times, (list, tuple)):
            raise ConfigError("feed_times must be a list")
        times = tuple(parse_hhmm(t) for t in raw_times)
        return cls(times, revolution)  # type: ignore[arg-type]

    def replace(
        self,
        *,
        feed_times: tuple[datetime.time, ...] | None = None,
        revolution: float | None = None,
    ) -> FeederConfig:
        """Return a validated copy with the given fields changed."""
        return FeederConfig(
            tuple(feed_times) if feed_times is not None else self.feed_times,  # type: ignore[arg-type]
            self.revolution if revolution is None else revolution,
        )


DEFAULT_CONFIG = FeederConfig(
    (datetime.time(8, 0), datetime.time(13, 0), datetime.time(18, 0)), 1.0
)


class ConfigStore:
    """Loads and atomically persists the feeder configuration."""

    def __init__(
        self,
        path: Path,
        bus: EventBus | None = None,
        default: FeederConfig = DEFAULT_CONFIG,
    ) -> None:
        self._path = Path(path)
        self._bus = bus
        self._default = default
        self._current = default

    @property
    def current(self) -> FeederConfig:
        return self._current

    def load(self) -> FeederConfig:
        """Read the config file; fall back to the default on any content problem."""
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._current = self._default
            return self._current
        except (OSError, UnicodeDecodeError) as exc:
            return self._reject(exc)
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ConfigError("config must be an object")
            self._current = FeederConfig.from_dict(data)
        except (ValueError, TypeError) as exc:
            return self._reject(exc)
        return self._current

    def _reject(self, exc: Exception) -> FeederConfig:
        log.error("invalid config file %s: %s", self._path, exc)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        target = self._path.with_name(f"{self._path.name}.corrupt-{stamp}")
        try:
            os.replace(self._path, target)
        except OSError as rename_exc:
            log.error("cannot move bad config aside: %s", rename_exc)
        self._current = self._default
        return self._current

    def update(self, config: FeederConfig) -> FeederConfig:
        """Persist a new config atomically, then publish it. Raises OSError on failure."""
        if config == self._current:
            return self._current
        self._write(config)
        self._current = config
        if self._bus is not None:
            self._bus.publish(Topic.CONFIG, config)
        return config

    def _write(self, config: FeederConfig) -> None:
        directory = self._path.parent
        directory.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, **config.to_dict()}
        text = json.dumps(payload, indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=self._path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self._path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
