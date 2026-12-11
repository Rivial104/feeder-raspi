import datetime
import subprocess

from feeder.domain import clock as clock_mod
from feeder.domain.clock import FakeClock, SystemClock


def test_fake_clock_advance_and_set():
    start = datetime.datetime(2025, 3, 1, 8, 0)
    c = FakeClock(start)
    assert c.now() == start
    assert c.monotonic() == 1000.0
    c.advance(90)
    assert c.now() == start + datetime.timedelta(seconds=90)
    assert c.monotonic() == 1090.0
    jump = datetime.datetime(2030, 1, 1)
    c.set(jump)
    assert c.now() == jump
    assert c.monotonic() == 1090.0


def test_fake_clock_sync_flag():
    c = FakeClock(synchronized=False)
    assert not c.is_synchronized()
    c.synchronized = True
    assert c.is_synchronized()


def test_system_clock_basic():
    c = SystemClock(require_sync=False, command=["false"])
    assert c.is_synchronized()
    assert c.now().tzinfo is None
    assert c.monotonic() <= c.monotonic()


def test_marker_present(tmp_path):
    marker = tmp_path / "synchronized"
    marker.touch()
    c = SystemClock(marker_path=marker, command=["false"])
    assert c.is_synchronized()


def _clock(tmp_path, cmd, **kw):
    return SystemClock(marker_path=tmp_path / "missing", command=cmd, **kw)


def test_command_yes_and_no(tmp_path):
    assert _clock(tmp_path, ["sh", "-c", "echo yes"]).is_synchronized()
    assert not _clock(tmp_path, ["sh", "-c", "echo no"]).is_synchronized()


def test_command_failure(tmp_path):
    assert not _clock(tmp_path, ["sh", "-c", "exit 3"]).is_synchronized()
    assert not _clock(tmp_path, ["/nonexistent/binary"]).is_synchronized()


def test_command_timeout(tmp_path, monkeypatch):
    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired("x", 2)

    monkeypatch.setattr(clock_mod.subprocess, "run", fake_run)
    assert not _clock(tmp_path, ["x"]).is_synchronized()


def test_caching(tmp_path, monkeypatch):
    calls = []
    real_run = subprocess.run

    def counting_run(*args, **kwargs):
        calls.append(args)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(clock_mod.subprocess, "run", counting_run)
    now = [100.0]
    c = _clock(tmp_path, ["sh", "-c", "echo yes"], cache_seconds=30)
    monkeypatch.setattr(c, "monotonic", lambda: now[0])
    assert c.is_synchronized()
    now[0] += 29
    assert c.is_synchronized()
    assert len(calls) == 1
    now[0] += 2
    assert c.is_synchronized()
    assert len(calls) == 2
