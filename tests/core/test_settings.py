from pathlib import Path

import pytest

from feeder.settings import Settings, SettingsError

ROOT = Path(__file__).resolve().parents[2]


def test_defaults():
    s = Settings.load()
    assert s.serial.port == "/dev/ttyAMA0"
    assert s.serial.max_attempts == 3
    assert s.camera.lores_size == (640, 360)
    assert not s.simulate


def test_example_file_loads():
    s = Settings.load(ROOT / "config" / "feeder.example.toml")
    assert s.serial.baudrate == 57600
    assert s.camera.main_size == (1920, 1080)
    assert s.storage.data_dir == Path("/var/lib/feeder")


def test_simulate_switches_camera_to_fake():
    s = Settings.load(simulate=True)
    assert s.simulate
    assert s.camera.backend == "fake"


def test_partial_section_keeps_defaults():
    s = Settings.from_dict({"serial": {"port": "/dev/ttyUSB0"}})
    assert s.serial.port == "/dev/ttyUSB0"
    assert s.serial.baudrate == 57600


def test_int_accepted_for_float():
    s = Settings.from_dict({"serial": {"heartbeat_interval_s": 2}})
    assert s.serial.heartbeat_interval_s == 2.0


@pytest.mark.parametrize(
    "raw",
    [
        {"nope": {}},
        {"serial": {"nope": 1}},
        {"serial": {"baudrate": "fast"}},
        {"serial": {"baudrate": True}},
        {"serial": 5},
    ],
)
def test_invalid(raw):
    with pytest.raises(SettingsError):
        Settings.from_dict(raw)


def test_missing_file(tmp_path):
    with pytest.raises(SettingsError):
        Settings.load(tmp_path / "missing.toml")
