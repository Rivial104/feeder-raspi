import json
import math
import os
from datetime import time

import pytest

from feeder.core.events import EventBus, Topic
from feeder.domain import config_store
from feeder.domain.config_store import (
    DEFAULT_CONFIG,
    ConfigError,
    ConfigStore,
    FeederConfig,
    parse_hhmm,
)

T = (time(8, 0), time(13, 0), time(18, 0))


@pytest.mark.parametrize(
    ("times", "rev"),
    [
        ((time(8, 0, 1), time(13, 0), time(18, 0)), 1.0),
        ((time(8, 0, 0, 5), time(13, 0), time(18, 0)), 1.0),
        ((time(8, 0), time(13, 0)), 1.0),
        ((time(8, 0),) * 4, 1.0),
        (("08:00", time(13, 0), time(18, 0)), 1.0),
        (T, 0),
        (T, -1),
        (T, 10.5),
        (T, math.nan),
        (T, math.inf),
        (T, True),
        (T, "1"),
    ],
)
def test_invalid(times, rev):
    with pytest.raises(ConfigError):
        FeederConfig(times, rev)


def test_valid_edges():
    assert FeederConfig(T, 10).revolution == 10
    assert FeederConfig((time(8, 0),) * 3, 1).revolution == 1
    assert FeederConfig(T, 2.0).revolution == 2  # whole number sent as float by the API


@pytest.mark.parametrize("value", [0, 0.5, 1.5, 11, -1, float("nan")])
def test_revolution_must_be_whole_1_to_10(value):
    with pytest.raises(ConfigError, match="whole number 1-10"):
        FeederConfig(T, value)


def test_dict_round_trip():
    cfg = FeederConfig(T, 3)
    assert cfg.to_dict() == {"feed_times": ["08:00", "13:00", "18:00"], "revolution": 3}
    assert FeederConfig.from_dict(cfg.to_dict()) == cfg


@pytest.mark.parametrize(
    "data",
    [
        [],
        {},
        {"feed_times": ["08:00", "13:00", "18:00"]},
        {"revolution": 1},
        {"feed_times": "08:00", "revolution": 1},
        {"feed_times": ["08:00", "13:00"], "revolution": 1},
        {"feed_times": ["08:00", "13:00", "x"], "revolution": 1},
        {"feed_times": ["08:00", 13, "18:00"], "revolution": 1},
        {"feed_times": ["08:00", "13:00", "18:00"], "revolution": "1"},
        {"feed_times": ["08:00", "13:00", "18:00"], "revolution": None},
    ],
)
def test_from_dict_errors(data):
    with pytest.raises(ConfigError):
        FeederConfig.from_dict(data)


def test_replace():
    cfg = DEFAULT_CONFIG.replace(revolution=2)
    assert cfg.revolution == 2
    assert cfg.feed_times == DEFAULT_CONFIG.feed_times
    new_times = (time(7, 0), time(12, 0), time(19, 30))
    assert cfg.replace(feed_times=new_times).feed_times == new_times
    with pytest.raises(ConfigError):
        cfg.replace(revolution=0)


def test_parse_hhmm():
    assert parse_hhmm("8:00") == time(8, 0)
    assert parse_hhmm("08:05") == time(8, 5)
    assert parse_hhmm("23:59") == time(23, 59)
    for bad in ["24:00", "12:60", "8", "8:0", "ab:cd", "", "08:00:00", "-1:00"]:
        with pytest.raises(ConfigError):
            parse_hhmm(bad)


def test_load_missing_does_not_write(tmp_path):
    path = tmp_path / "cfg.json"
    store = ConfigStore(path)
    assert store.load() == DEFAULT_CONFIG
    assert store.current == DEFAULT_CONFIG
    assert not path.exists()


def test_load_valid(tmp_path):
    path = tmp_path / "cfg.json"
    path.write_text(
        json.dumps({"version": 1, "feed_times": ["07:30", "12:00", "17:45"], "revolution": 3})
    )
    store = ConfigStore(path)
    cfg = store.load()
    assert cfg.feed_times == (time(7, 30), time(12, 0), time(17, 45))
    assert cfg.revolution == 3
    assert store.current == cfg


@pytest.mark.parametrize(
    "content",
    ["{not json", "[]", json.dumps({"feed_times": ["08:00"], "revolution": 1}), ""],
)
def test_load_corrupt_is_renamed(tmp_path, content):
    path = tmp_path / "cfg.json"
    path.write_text(content)
    store = ConfigStore(path)
    assert store.load() == DEFAULT_CONFIG
    assert not path.exists()
    moved = list(tmp_path.glob("cfg.json.corrupt-*"))
    assert len(moved) == 1
    assert moved[0].read_text() == content


def test_update_persists_and_publishes(tmp_path):
    path = tmp_path / "sub" / "cfg.json"
    bus = EventBus()
    seen = []
    bus.on(Topic.CONFIG, lambda e: seen.append(e.payload))
    store = ConfigStore(path, bus)
    cfg = DEFAULT_CONFIG.replace(revolution=3)
    assert store.update(cfg) == cfg
    assert store.current == cfg
    assert seen == [cfg]
    assert json.loads(path.read_text())["version"] == 1
    assert ConfigStore(path).load() == cfg
    assert [p.name for p in path.parent.iterdir()] == ["cfg.json"]


def test_update_equal_does_not_write_or_publish(tmp_path):
    path = tmp_path / "cfg.json"
    bus = EventBus()
    seen = []
    bus.on(Topic.CONFIG, lambda e: seen.append(e.payload))
    store = ConfigStore(path, bus)
    assert store.update(DEFAULT_CONFIG) == DEFAULT_CONFIG
    assert seen == []
    assert not path.exists()


def test_failed_write_keeps_old_value(tmp_path, monkeypatch):
    path = tmp_path / "cfg.json"
    bus = EventBus()
    seen = []
    bus.on(Topic.CONFIG, lambda e: seen.append(e.payload))
    store = ConfigStore(path, bus)

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(config_store.os, "replace", boom)
    with pytest.raises(OSError):
        store.update(DEFAULT_CONFIG.replace(revolution=2))
    assert store.current == DEFAULT_CONFIG
    assert seen == []
    assert not path.exists()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_read_only_dir(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        store = ConfigStore(ro / "cfg.json")
        with pytest.raises(OSError):
            store.update(DEFAULT_CONFIG.replace(revolution=2))
        assert store.current == DEFAULT_CONFIG
    finally:
        ro.chmod(0o700)
