"""Application settings loaded from a TOML file.

Settings are static: they change only with a restart. The feeder configuration
that users edit at runtime (feed times, revolutions) lives in domain.config_store.
"""

from __future__ import annotations

import dataclasses
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal


class SettingsError(ValueError):
    """Raised when the settings file is malformed or holds an unknown key."""


@dataclass(frozen=True)
class SerialSettings:
    port: str = "/dev/ttyAMA0"
    baudrate: int = 57600
    reply_timeout_ms: int = 200
    max_attempts: int = 3  # total sends: first + 2 retries
    heartbeat_interval_s: float = 1.0


@dataclass(frozen=True)
class CameraSettings:
    backend: Literal["picamera2", "fake"] = "picamera2"
    fps: int = 15
    main_size: tuple[int, int] = (1920, 1080)
    lores_size: tuple[int, int] = (640, 360)
    preview_fps: int = 10
    jpeg_quality: int = 75
    focus: str = "auto"  # "auto" (continuous AF) or lens position in dioptres, e.g. "2.5"


@dataclass(frozen=True)
class WebSettings:
    host: str = "127.0.0.1"
    port: int = 8080


@dataclass(frozen=True)
class StorageSettings:
    data_dir: Path = Path("/var/lib/feeder")


@dataclass(frozen=True)
class CaptureSettings:
    """Motion-triggered photos (stage 10.1): a dataset for bird detection and species."""

    enabled: bool = True
    dir: str = "captures"  # relative to storage.data_dir, or absolute
    max_storage_gb: float = 5.0  # oldest photos are deleted above this
    active_hours: str = ""  # "" = always; or local "HH:MM-HH:MM" (may wrap midnight)
    analysis_fps: float = 5.0
    pixel_threshold: int = 25  # luma difference counted as change
    min_area: float = 0.005  # fraction of the picture that must change
    max_area: float = 0.6  # above this it is a lighting change, not motion
    confirm_frames: int = 2
    capture_interval_s: float = 2.0  # at most one photo per interval during an event
    max_per_event: int = 10
    quiet_s: float = 3.0  # an event ends after this long without motion
    photo_quality: int = 90


@dataclass(frozen=True)
class DetectorSettings:
    """Object detector that tags saved captures (stage 10.2): bird, cat, ..."""

    enabled: bool = True
    backend: Literal["onnx", "fake"] = "onnx"
    model: str = "models/yolo11n.onnx"  # relative to storage.data_dir, or absolute
    confidence: float = 0.25  # Ultralytics default; lower finds more, with more mistakes
    threads: int = 2
    backlog: int = (
        200  # untagged captures (e.g. from before the model was installed) to tag at start
    )
    keep_only_animals: bool = True  # delete photos in which no bird/cat/... was detected


@dataclass(frozen=True)
class VisionSettings:
    """Reserved (analysis on a PC). Not used yet; kept so existing config files still load."""

    enabled: bool = False
    mode: Literal["local", "remote"] = "local"


@dataclass(frozen=True)
class Settings:
    serial: SerialSettings = field(default_factory=SerialSettings)
    camera: CameraSettings = field(default_factory=CameraSettings)
    web: WebSettings = field(default_factory=WebSettings)
    storage: StorageSettings = field(default_factory=StorageSettings)
    capture: CaptureSettings = field(default_factory=CaptureSettings)
    detector: DetectorSettings = field(default_factory=DetectorSettings)
    vision: VisionSettings = field(default_factory=VisionSettings)
    simulate: bool = False  # --sim: STM simulator + fake camera instead of hardware

    @classmethod
    def load(cls, path: Path | None = None, *, simulate: bool = False) -> Settings:
        """Load settings from ``path``; missing keys keep their defaults."""
        raw: dict[str, Any] = {}
        if path is not None:
            try:
                raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError) as exc:
                raise SettingsError(f"cannot read settings {path}: {exc}") from exc
        settings = cls.from_dict(raw)
        if simulate:
            storage = settings.storage
            if storage.data_dir == StorageSettings().data_dir:
                storage = StorageSettings(data_dir=Path("data"))  # writable on a dev machine
            settings = dataclasses.replace(
                settings,
                simulate=True,
                camera=dataclasses.replace(settings.camera, backend="fake"),
                detector=dataclasses.replace(settings.detector, backend="fake"),
                storage=storage,
            )
        return settings

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Settings:
        sections = {f.name: f for f in dataclasses.fields(cls) if f.name != "simulate"}
        unknown = set(raw) - set(sections)
        if unknown:
            raise SettingsError(f"unknown settings section(s): {sorted(unknown)}")
        kwargs = {}
        for name, value in raw.items():
            section_cls = type(getattr(cls(), name))
            kwargs[name] = _build_section(section_cls, name, value)
        return cls(**kwargs)


def _build_section(section_cls: type, name: str, value: Any) -> Any:
    if not isinstance(value, dict):
        raise SettingsError(f"[{name}] must be a table")
    defaults = section_cls()
    fields = {f.name for f in dataclasses.fields(section_cls)}
    unknown = set(value) - fields
    if unknown:
        raise SettingsError(f"unknown key(s) in [{name}]: {sorted(unknown)}")
    kwargs = {}
    for key, item in value.items():
        default = getattr(defaults, key)
        if isinstance(default, tuple):
            item = tuple(item)
        elif isinstance(default, Path):
            item = Path(item)
        elif isinstance(default, float) and isinstance(item, int):
            item = float(item)
        if not isinstance(item, type(default)) or isinstance(item, bool) != isinstance(
            default, bool
        ):
            raise SettingsError(
                f"[{name}].{key} must be {type(default).__name__}, got {type(item).__name__}"
            )
        kwargs[key] = item
    return section_cls(**kwargs)
