"""Self-diagnostic (python -m feeder --check)."""

from __future__ import annotations

import asyncio
import dataclasses
import socket
import sys
import time
from pathlib import Path

import pytest

from feeder.__main__ import main
from feeder.doctor import CheckResult, Doctor, Status
from feeder.domain.clock import FakeClock
from feeder.settings import CameraSettings, SerialSettings, Settings, StorageSettings, WebSettings
from feeder.sim.pty_runner import PtySimulator
from feeder.sim.stm_simulator import StmSimulator


def make_settings(tmp_path: Path, **kw) -> Settings:
    base = Settings(
        serial=SerialSettings(port=str(tmp_path / "nope")),
        camera=CameraSettings(backend="fake"),
        storage=StorageSettings(data_dir=tmp_path),
        web=WebSettings(port=1),
    )
    return dataclasses.replace(base, **kw)


def run_one(doctor: Doctor, name: str) -> list[CheckResult]:
    return [r for r in doctor.run() if r.name == name]


def one(results: list[CheckResult], name: str) -> CheckResult:
    (r,) = [r for r in results if r.name == name]
    return r


class FakeSerial:
    """Returns scripted bytes (then nothing) and records writes."""

    def __init__(self, data: bytes = b"") -> None:
        self.data = data
        self.written = b""
        self.closed = False

    def __call__(self, *args, **kwargs) -> FakeSerial:
        return self

    def read(self, n: int = 1) -> bytes:
        if not self.data:
            time.sleep(0.01)
            return b""
        chunk, self.data = self.data[:n], self.data[n:]
        return chunk

    def write(self, data: bytes) -> int:
        self.written += data
        return len(data)

    def close(self) -> None:
        self.closed = True


def no_cmd(cmd: list[str]) -> tuple[int, str]:
    return 127, ""


# -- settings / data dir -----------------------------------------------------------------


def test_settings_detail(tmp_path):
    d = Doctor(make_settings(tmp_path), config_path=Path("/etc/feeder.toml"), run_command=no_cmd)
    r = one(d.run(), "settings")
    assert r.status is Status.OK
    assert "/etc/feeder.toml" in r.detail and "nope" in r.detail and "8080" not in r.detail
    assert str(tmp_path) in r.detail


def test_data_dir_ok(tmp_path):
    r = one(Doctor(make_settings(tmp_path), run_command=no_cmd).run(), "data dir")
    assert r.status is Status.OK
    assert list(tmp_path.iterdir()) == []  # temp file removed


def test_data_dir_missing_fails(tmp_path):
    s = make_settings(tmp_path, storage=StorageSettings(data_dir=tmp_path / "missing"))
    assert one(Doctor(s, run_command=no_cmd).run(), "data dir").status is Status.FAIL


def test_data_dir_default_missing_warns(tmp_path):
    s = make_settings(tmp_path, storage=StorageSettings(data_dir=Path("/var/lib/feeder")))
    r = one(Doctor(s, run_command=no_cmd).run(), "data dir")
    if not Path("/var/lib/feeder").is_dir():
        assert r.status is Status.WARN
        assert "StateDirectory" in r.hint


def test_data_dir_not_writable(tmp_path):
    f = tmp_path / "file"
    f.write_text("x")
    s = make_settings(tmp_path, storage=StorageSettings(data_dir=f))
    assert one(Doctor(s, run_command=no_cmd).run(), "data dir").status is Status.FAIL


# -- boot config -------------------------------------------------------------------------


def boot(tmp_path: Path, config: str, cmdline: str) -> Path:
    b = tmp_path / "boot"
    b.mkdir()
    (b / "config.txt").write_text(config)
    (b / "cmdline.txt").write_text(cmdline)
    return b


def boot_results(tmp_path: Path, b: Path) -> list[CheckResult]:
    d = Doctor(make_settings(tmp_path), boot_dir=b, run_command=no_cmd)
    return d._check_boot()


def test_boot_ok(tmp_path):
    b = boot(tmp_path, "[all]\ndtparam=uart0=on\n", "console=tty1 root=/dev/sda2 rootwait")
    assert [r.status for r in boot_results(tmp_path, b)] == [Status.OK, Status.OK]


def test_boot_uart_missing_or_commented(tmp_path):
    b = boot(tmp_path, "#dtparam=uart0=on\n", "console=tty1")
    r = boot_results(tmp_path, b)[0]
    assert r.status is Status.FAIL and "dtparam=uart0=on" in r.hint


def test_boot_serial_console_fails(tmp_path):
    b = boot(tmp_path, "dtparam=uart0\n", "console=serial0,115200 console=tty1 rootwait")
    res = boot_results(tmp_path, b)
    assert res[0].status is Status.OK
    assert res[1].status is Status.FAIL and "raspi-config" in res[1].hint


def test_boot_dir_missing_skips(tmp_path):
    d = Doctor(make_settings(tmp_path), boot_dir=tmp_path / "none", run_command=no_cmd)
    assert one(d.run(), "boot config").status is Status.SKIP


# -- serial port -------------------------------------------------------------------------


def test_port_missing(tmp_path):
    results = Doctor(make_settings(tmp_path), run_command=no_cmd).run()
    assert one(results, "serial port").status is Status.FAIL
    assert "uart0" in one(results, "serial port").hint
    assert one(results, "STM link").status is Status.SKIP


def test_port_permission(tmp_path):
    import serial

    port = tmp_path / "tty"
    port.write_text("")
    s = make_settings(tmp_path, serial=SerialSettings(port=str(port)))

    def boom(*a, **k):
        raise serial.SerialException(13, "could not open port: Permission denied")

    r = one(Doctor(s, serial_factory=boom, run_command=no_cmd).run(), "serial port")
    assert r.status is Status.FAIL and "dialout" in r.hint


def test_port_busy(tmp_path):
    import serial

    port = tmp_path / "tty"
    port.write_text("")
    s = make_settings(tmp_path, serial=SerialSettings(port=str(port)))

    def boom(*a, **k):
        raise serial.SerialException("Could not exclusively lock port")

    r = one(Doctor(s, serial_factory=boom, run_command=no_cmd).run(), "serial port")
    assert r.status is Status.FAIL and "systemctl stop feeder" in r.hint


# -- STM link ----------------------------------------------------------------------------


def stm_settings(tmp_path: Path) -> Settings:
    port = tmp_path / "tty"
    port.write_text("")
    return make_settings(tmp_path, serial=SerialSettings(port=str(port)))


def test_stm_no_data(tmp_path):
    fake = FakeSerial()
    d = Doctor(stm_settings(tmp_path), serial_factory=fake, stm_timeout=0.2, run_command=no_cmd)
    r = one(d.run(), "STM link")
    assert r.status is Status.FAIL and "PA9" in r.hint
    assert fake.written  # heartbeat was sent
    assert fake.closed


def test_stm_garbage(tmp_path):
    fake = FakeSerial(b"\xaa\x01\x02\x03garbage-without-valid-crc" * 3)
    d = Doctor(stm_settings(tmp_path), serial_factory=fake, stm_timeout=0.2, run_command=no_cmd)
    r = one(d.run(), "STM link")
    assert r.status is Status.FAIL
    assert "wrong baud rate" in r.hint and "crc_errors" in r.detail


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs a Linux pty")
async def test_stm_against_simulator_pty(tmp_path):
    runner = PtySimulator(StmSimulator(status_interval=0.05))
    path = await runner.start()
    try:
        s = make_settings(tmp_path, serial=SerialSettings(port=path))
        d = Doctor(s, stm_timeout=2.0, run_command=no_cmd)
        results = await asyncio.to_thread(d.run)
    finally:
        await runner.stop()
    assert one(results, "serial port").status is Status.OK
    r = one(results, "STM link")
    assert r.status is Status.OK, r
    assert "STATUS seq" in r.detail and "state WAITING" in r.detail and "revolution" in r.detail


# -- clock -------------------------------------------------------------------------------


def tz_cmd(tz: str):
    return lambda cmd: (0, tz + "\n") if cmd[0] == "timedatectl" else (127, "")


def test_clock_ok(tmp_path):
    d = Doctor(make_settings(tmp_path), run_command=tz_cmd("Europe/Warsaw"), clock=FakeClock())
    r = one(d.run(), "clock")
    assert r.status is Status.OK and "Europe/Warsaw" in r.detail


def test_clock_not_synced(tmp_path):
    clock = FakeClock(synchronized=False)
    d = Doctor(make_settings(tmp_path), run_command=tz_cmd("Europe/Warsaw"), clock=clock)
    r = one(d.run(), "clock")
    assert r.status is Status.WARN and "TIME_SYNC" in r.hint


def test_clock_utc_warns(tmp_path):
    d = Doctor(make_settings(tmp_path), run_command=tz_cmd("UTC"), clock=FakeClock())
    r = one(d.run(), "clock")
    assert r.status is Status.WARN and "UTC" in r.hint


# -- camera ------------------------------------------------------------------------------


def cam_settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path, camera=CameraSettings(backend="picamera2"))


def test_camera_fake_skips(tmp_path):
    assert one(Doctor(make_settings(tmp_path), run_command=no_cmd).run(), "camera").status is (
        Status.SKIP
    )


def test_camera_ok(tmp_path):
    d = Doctor(
        cam_settings(tmp_path), camera_info=lambda: [{"Model": "imx708"}], run_command=no_cmd
    )
    r = one(d.run(), "camera")
    assert r.status is Status.OK and "imx708" in r.detail


def test_camera_none(tmp_path):
    d = Doctor(cam_settings(tmp_path), camera_info=lambda: [], run_command=no_cmd)
    r = one(d.run(), "camera")
    assert r.status is Status.FAIL and "22-pin" in r.hint


def test_camera_import_error(tmp_path):
    def missing() -> list[dict]:
        raise ImportError("picamera2")

    r = one(Doctor(cam_settings(tmp_path), camera_info=missing, run_command=no_cmd).run(), "camera")
    assert r.status is Status.FAIL and "system-site-packages" in r.hint


def test_unexpected_exception_becomes_fail(tmp_path):
    def boom() -> list[dict]:
        raise RuntimeError("kaput")

    r = one(Doctor(cam_settings(tmp_path), camera_info=boom, run_command=no_cmd).run(), "camera")
    assert r.status is Status.FAIL and "kaput" in r.detail


# -- web port / service ------------------------------------------------------------------


def test_web_listening_and_free(tmp_path):
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        port = srv.getsockname()[1]
        s = make_settings(tmp_path, web=WebSettings(port=port))
        r = one(Doctor(s, run_command=no_cmd).run(), "web port")
        assert r.status is Status.OK and "listening" in r.detail
    r = one(Doctor(s, run_command=no_cmd).run(), "web port")
    assert r.status is Status.OK and "free" in r.detail


@pytest.mark.parametrize(
    ("code", "out", "status"),
    [(0, "active\n", Status.OK), (3, "inactive\n", Status.WARN), (127, "", Status.SKIP)],
)
def test_service(tmp_path, code, out, status):
    d = Doctor(make_settings(tmp_path), run_command=lambda cmd: (code, out))
    assert one(d.run(), "service").status is status


# -- report / exit code / main -----------------------------------------------------------


SAMPLE = [
    CheckResult("alpha", Status.OK, "fine"),
    CheckResult("beta", Status.FAIL, "broken", "do the fix"),
    CheckResult("gamma", Status.SKIP, "n/a"),
]


def test_report_plain(tmp_path):
    text = Doctor(make_settings(tmp_path)).report(SAMPLE, color=False)
    assert "\033" not in text
    assert "[ OK ] alpha" in text and "[FAIL] beta" in text and "[SKIP] gamma" in text
    lines = text.splitlines()
    i = next(n for n, ln in enumerate(lines) if "beta" in ln)
    assert "do the fix" in lines[i + 1] and lines[i + 1].startswith(" ")


def test_report_color(tmp_path):
    assert "\033[31m" in Doctor(make_settings(tmp_path)).report(SAMPLE, color=True)


def test_exit_code():
    assert Doctor.exit_code(SAMPLE) == 1
    assert Doctor.exit_code(SAMPLE[:1] + SAMPLE[2:]) == 0
    assert Doctor.exit_code([CheckResult("w", Status.WARN, "")]) == 0


def test_main_check_missing_port(tmp_path, capsys):
    cfg = tmp_path / "feeder.toml"
    cfg.write_text(
        f'[serial]\nport = "{tmp_path}/missing"\n'
        f'[storage]\ndata_dir = "{tmp_path}"\n'
        '[camera]\nbackend = "fake"\n[web]\nport = 1\n'
    )
    assert main(["--check", "--config", str(cfg)]) == 1
    out = capsys.readouterr().out
    assert "serial port" in out and "FAIL" in out


def _deny_write(*args, **kwargs):
    raise PermissionError(13, "Permission denied")


def test_data_dir_owned_by_service_user_is_ok(tmp_path, monkeypatch):
    import feeder.doctor as doctor_module

    monkeypatch.setattr(doctor_module.tempfile, "NamedTemporaryFile", _deny_write)
    monkeypatch.setattr(doctor_module, "_owner", lambda path: "feeder")
    monkeypatch.setattr(doctor_module, "_current_user", lambda: "rivial")
    r = one(Doctor(make_settings(tmp_path), run_command=no_cmd).run(), "data dir")
    assert r.status is Status.OK
    assert "belongs to feeder" in r.detail


def test_data_dir_not_writable_for_its_owner_fails(tmp_path, monkeypatch):
    import feeder.doctor as doctor_module

    monkeypatch.setattr(doctor_module.tempfile, "NamedTemporaryFile", _deny_write)
    monkeypatch.setattr(doctor_module, "_owner", lambda path: "rivial")
    monkeypatch.setattr(doctor_module, "_current_user", lambda: "rivial")
    r = one(Doctor(make_settings(tmp_path), run_command=no_cmd).run(), "data dir")
    assert r.status is Status.FAIL


def test_quiet_libcamera_respects_explicit_setting(monkeypatch):
    import logging

    from feeder.camera.picamera2_camera import quiet_libcamera

    monkeypatch.setenv("LIBCAMERA_LOG_LEVELS", "*:DEBUG")
    quiet_libcamera()
    import os

    assert os.environ["LIBCAMERA_LOG_LEVELS"] == "*:DEBUG"
    assert logging.getLogger("picamera2").level == logging.WARNING
    monkeypatch.delenv("LIBCAMERA_LOG_LEVELS")
    quiet_libcamera()
    assert os.environ["LIBCAMERA_LOG_LEVELS"] == "*:ERROR"


def _detector_settings(tmp_path, **kw):
    s = make_settings(tmp_path)
    return dataclasses.replace(s, detector=dataclasses.replace(s.detector, **kw))


def test_detector_skipped_when_fake_or_disabled(tmp_path):
    for kw in ({"backend": "fake"}, {"enabled": False}):
        s = _detector_settings(tmp_path, **kw)
        assert one(Doctor(s, run_command=no_cmd).run(), "detector").status is Status.SKIP


def test_detector_missing_model_warns(tmp_path):
    s = _detector_settings(tmp_path, model="models/none.onnx")
    r = one(Doctor(s, run_command=no_cmd).run(), "detector")
    assert r.status is Status.WARN and "export_yolo" in r.hint


def test_detector_model_present(tmp_path):
    model = tmp_path / "m.onnx"
    model.write_bytes(b"x" * 2048)
    s = _detector_settings(tmp_path, model=str(model))
    r = one(Doctor(s, run_command=no_cmd).run(), "detector")
    assert r.status is Status.OK
