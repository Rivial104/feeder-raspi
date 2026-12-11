"""Self-diagnostic for hardware bring-up: ``python -m feeder --check``.

Each check reports OK / WARN / FAIL / SKIP and, when something is wrong, a hint with the fix.
External effects (commands, serial port, camera enumeration) are injectable for tests.
"""

from __future__ import annotations

import contextlib
import errno
import os
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import serial

from feeder.domain.clock import Clock, SystemClock
from feeder.protocol.frame import MsgType
from feeder.protocol.messages import Heartbeat, ProtocolError, StatusMessage
from feeder.protocol.parser import FrameParser
from feeder.settings import Settings

_DEFAULT_DATA_DIR = Path("/var/lib/feeder")
_UART_HINT = (
    "enable the UART: add 'dtparam=uart0=on' to /boot/firmware/config.txt and reboot "
    "(see docs/hardware-test.md)"
)
_CONSOLE_HINT = (
    "disable the serial login shell: sudo raspi-config -> Interface Options -> Serial Port "
    "-> login shell: No (keep the hardware port enabled), then reboot"
)


class Status(StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    detail: str
    hint: str = ""


RunCommand = Callable[[list[str]], tuple[int, str]]
SerialFactory = Callable[..., Any]


def default_run_command(cmd: list[str]) -> tuple[int, str]:
    """Run a command; return (exit code, stdout). Missing binary gives (127, '')."""
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
    except FileNotFoundError:
        return 127, ""
    except (OSError, subprocess.SubprocessError) as exc:
        return 126, str(exc)
    return proc.returncode, proc.stdout


def _owner(path: Path) -> str | None:
    try:
        return path.owner()
    except (OSError, KeyError, NotImplementedError):
        return None


def _current_user() -> str:
    import getpass

    try:
        return getpass.getuser()
    except Exception:
        return str(os.getuid())


def _picamera2_info() -> list[dict]:
    from feeder.camera.picamera2_camera import quiet_libcamera

    quiet_libcamera()
    from picamera2 import Picamera2  # type: ignore[import-not-found]

    return list(Picamera2.global_camera_info())


class Doctor:
    """Runs the bring-up checks in order."""

    def __init__(
        self,
        settings: Settings,
        *,
        config_path: Path | None = None,
        boot_dir: Path = Path("/boot/firmware"),
        stm_timeout: float = 3.0,
        run_command: RunCommand = default_run_command,
        serial_factory: SerialFactory = serial.Serial,
        camera_info: Callable[[], list[dict]] | None = None,
        clock: Clock | None = None,
        tcp_timeout: float = 0.5,
    ) -> None:
        self._s = settings
        self._config_path = config_path
        self._boot_dir = Path(boot_dir)
        self._stm_timeout = stm_timeout
        self._run = run_command
        self._serial = serial_factory
        self._camera_info = camera_info or _picamera2_info
        self._clock = clock or SystemClock(require_sync=True)
        self._tcp_timeout = tcp_timeout
        self._port_ok = False

    def run(self) -> list[CheckResult]:
        checks: list[tuple[str, Callable[[], list[CheckResult]]]] = [
            ("settings", self._check_settings),
            ("data dir", self._check_data_dir),
            ("boot config", self._check_boot),
            ("serial port", self._check_port),
            ("STM link", self._check_stm),
            ("clock", self._check_clock),
            ("camera", self._check_camera),
            ("detector", self._check_detector),
            ("web port", self._check_web),
            ("service", self._check_service),
        ]
        results: list[CheckResult] = []
        for name, check in checks:
            try:
                results.extend(check())
            except Exception as exc:  # a diagnostic must never crash
                results.append(CheckResult(name, Status.FAIL, f"{type(exc).__name__}: {exc}"))
        return results

    # -- reporting -------------------------------------------------------------------------

    def report(self, results: list[CheckResult], color: bool = False) -> str:
        """Render results as aligned text; hints go on an indented line below."""
        colors = {Status.OK: "32", Status.WARN: "33", Status.FAIL: "31", Status.SKIP: "90"}
        labels = {Status.OK: " OK ", Status.WARN: "WARN", Status.FAIL: "FAIL", Status.SKIP: "SKIP"}
        width = max((len(r.name) for r in results), default=0)
        lines: list[str] = []
        for r in results:
            label = f"[{labels[r.status]}]"
            if color:
                label = f"\033[{colors[r.status]}m{label}\033[0m"
            lines.append(f"{label} {r.name.ljust(width)}  {r.detail}")
            if r.hint:
                lines.append(f"       {' ' * width}  -> {r.hint}")
        counts = {s: sum(1 for r in results if r.status is s) for s in Status}
        lines.append("")
        lines.append(
            f"{counts[Status.OK]} ok, {counts[Status.WARN]} warn, "
            f"{counts[Status.FAIL]} fail, {counts[Status.SKIP]} skipped"
        )
        return "\n".join(lines)

    @staticmethod
    def exit_code(results: list[CheckResult]) -> int:
        """1 if any check failed, else 0."""
        return 1 if any(r.status is Status.FAIL for r in results) else 0

    # -- checks ----------------------------------------------------------------------------

    def _check_settings(self) -> list[CheckResult]:
        src = str(self._config_path) if self._config_path else "built-in defaults (no --config)"
        detail = (
            f"{src}; serial {self._s.serial.port} @ {self._s.serial.baudrate}; "
            f"web http://{self._s.web.host}:{self._s.web.port}; data {self._s.storage.data_dir}"
        )
        return [CheckResult("settings", Status.OK, detail)]

    def _check_data_dir(self) -> list[CheckResult]:
        d = Path(self._s.storage.data_dir)
        if not d.is_dir():
            if d == _DEFAULT_DATA_DIR:
                return [
                    CheckResult(
                        "data dir",
                        Status.WARN,
                        f"{d} does not exist",
                        "created by systemd StateDirectory at first start",
                    )
                ]
            return [
                CheckResult(
                    "data dir",
                    Status.FAIL,
                    f"{d} does not exist",
                    f"create it: mkdir -p {d} (or change [storage].data_dir)",
                )
            ]
        try:
            with tempfile.NamedTemporaryFile(dir=d, prefix=".doctor-"):
                pass
        except OSError as exc:
            owner, me = _owner(d), _current_user()
            if isinstance(exc, PermissionError) and owner and owner != me:
                # The usual case on the Pi: /var/lib/feeder belongs to the service user.
                return [
                    CheckResult(
                        "data dir",
                        Status.OK,
                        f"{d} belongs to {owner} (writable for the service running as {owner}, "
                        f"not for {me})",
                    )
                ]
            return [
                CheckResult(
                    "data dir",
                    Status.FAIL,
                    f"{d} is not writable: {exc}",
                    "fix ownership/permissions for the user running the feeder",
                )
            ]
        return [CheckResult("data dir", Status.OK, f"{d} exists and is writable")]

    def _check_boot(self) -> list[CheckResult]:
        if not self._boot_dir.is_dir():
            return [
                CheckResult("boot config", Status.SKIP, f"{self._boot_dir} not found (not a Pi?)")
            ]
        results: list[CheckResult] = []
        config = self._boot_dir / "config.txt"
        try:
            lines = [ln.strip() for ln in config.read_text(errors="replace").splitlines()]
        except OSError as exc:
            lines = []
            results.append(CheckResult("boot config", Status.FAIL, f"cannot read {config}: {exc}"))
        else:
            enabled = any(
                ln.replace(" ", "") in ("dtparam=uart0", "dtparam=uart0=on") for ln in lines
            )
            if enabled:
                results.append(CheckResult("boot config", Status.OK, "dtparam=uart0=on is set"))
            else:
                results.append(
                    CheckResult(
                        "boot config",
                        Status.FAIL,
                        f"dtparam=uart0=on missing in {config}",
                        _UART_HINT,
                    )
                )
        cmdline = self._boot_dir / "cmdline.txt"
        try:
            text = cmdline.read_text(errors="replace")
        except OSError as exc:
            results.append(
                CheckResult("boot cmdline", Status.FAIL, f"cannot read {cmdline}: {exc}")
            )
            return results
        bad = [t for t in text.split() if t in ("console=serial0,115200", "console=ttyAMA0,115200")]
        bad += [
            t
            for t in text.split()
            if t.startswith(("console=serial0", "console=ttyAMA0")) and t not in bad
        ]
        if bad:
            results.append(
                CheckResult(
                    "boot cmdline", Status.FAIL, f"serial console enabled ({bad[0]})", _CONSOLE_HINT
                )
            )
        else:
            results.append(CheckResult("boot cmdline", Status.OK, "no serial console on the UART"))
        return results

    def _check_port(self) -> list[CheckResult]:
        port = self._s.serial.port
        name = "serial port"
        if not os.path.exists(port):
            return [CheckResult(name, Status.FAIL, f"{port} does not exist", _UART_HINT)]
        if not os.access(port, os.R_OK | os.W_OK):
            return [
                CheckResult(
                    name,
                    Status.FAIL,
                    f"no read/write access to {port}",
                    "add the user to dialout: sudo usermod -aG dialout $USER, then log in again",
                )
            ]
        try:
            ser = self._serial(port, self._s.serial.baudrate, timeout=0.1, exclusive=True)
        except (serial.SerialException, OSError) as exc:
            return [self._port_error(port, exc)]
        with contextlib.suppress(Exception):
            ser.close()
        self._port_ok = True
        return [CheckResult(name, Status.OK, f"{port} can be opened exclusively")]

    @staticmethod
    def _port_error(port: str, exc: Exception) -> CheckResult:
        text = str(exc)
        code = getattr(exc, "errno", None)
        low = text.lower()
        name = "serial port"
        if code == errno.ENOENT or "no such file" in low:
            return CheckResult(name, Status.FAIL, f"{port} does not exist", _UART_HINT)
        if code in (errno.EACCES, errno.EPERM) or "permission" in low:
            return CheckResult(
                name,
                Status.FAIL,
                f"permission denied on {port}",
                "add the user to dialout: sudo usermod -aG dialout $USER, then log in again",
            )
        if code in (errno.EAGAIN, errno.EBUSY) or "lock" in low or "busy" in low:
            return CheckResult(
                name,
                Status.FAIL,
                f"{port} is busy: {text}",
                "is the feeder service or another program using it? (sudo systemctl stop feeder)",
            )
        return CheckResult(name, Status.FAIL, f"cannot open {port}: {text}")

    def _check_stm(self) -> list[CheckResult]:
        name = "STM link"
        if not self._port_ok:
            return [CheckResult(name, Status.SKIP, "serial port check failed")]
        cfg = self._s.serial
        try:
            ser = self._serial(cfg.port, cfg.baudrate, timeout=0.1, exclusive=True)
        except (serial.SerialException, OSError) as exc:
            r = self._port_error(cfg.port, exc)
            return [CheckResult(name, r.status, r.detail, r.hint)]
        parser = FrameParser()
        total = 0
        status: StatusMessage | None = None
        try:
            deadline = time.monotonic() + self._stm_timeout
            next_hb = 0.0
            seq = 0
            while status is None and time.monotonic() < deadline:
                now = time.monotonic()
                if now >= next_hb:
                    ser.write(Heartbeat().to_frame(seq).encode())
                    seq = (seq + 1) % 256
                    next_hb = now + 1.0
                data = ser.read(64)
                if not data:
                    continue
                total += len(data)
                for frame in parser.feed(data, time.monotonic()):
                    if frame.type == MsgType.STATUS:
                        try:
                            status = StatusMessage.from_frame(frame)
                        except ProtocolError:
                            continue
                        break
        finally:
            with contextlib.suppress(Exception):
                ser.close()
        if status is not None:
            feed = "/".join(f"{t:%H:%M}" for t in status.feed_times)
            detail = (
                f"STATUS seq {status.seq}, state {status.logic_state.name}, "
                f"STM clock {status.time:%H:%M:%S}, feed times {feed}, "
                f"revolution {status.revolution:g}"
            )
            return [CheckResult(name, Status.OK, detail)]
        if total == 0:
            return [
                CheckResult(
                    name,
                    Status.FAIL,
                    f"no data in {self._stm_timeout:g} s",
                    "no data: check wiring (STM TX PA9 -> Pi GPIO15 pin 10, GND) and that "
                    "the STM is powered/flashed",
                )
            ]
        st = parser.stats
        return [
            CheckResult(
                name,
                Status.FAIL,
                f"{total} bytes received, no valid frame "
                f"(crc_errors {st.crc_errors}, discarded_bytes {st.discarded_bytes})",
                "data received but no valid frame: wrong baud rate or swapped/noisy lines",
            )
        ]

    def _check_clock(self) -> list[CheckResult]:
        code, out = self._run(["timedatectl", "show", "-p", "Timezone", "--value"])
        tz = out.strip() if code == 0 else ""
        if not tz:
            with contextlib.suppress(OSError):
                tz = Path("/etc/timezone").read_text().strip()
        synced = self._clock.is_synchronized()
        tz_text = f"timezone {tz or 'unknown'}"
        problems: list[str] = []
        if not synced:
            problems.append("NTP not synchronized: the feeder will not send TIME_SYNC until it is")
        if tz in ("", "UTC", "Etc/UTC", "Etc/UCT"):
            problems.append(
                "timezone is UTC/unknown: feed times use local time (sudo raspi-config)"
            )
        if problems:
            detail = ("NTP synchronized, " if synced else "NTP not synchronized, ") + tz_text
            return [CheckResult("clock", Status.WARN, detail, "; ".join(problems))]
        return [CheckResult("clock", Status.OK, f"NTP synchronized, {tz_text}")]

    def _check_detector(self) -> list[CheckResult]:
        d = self._s.detector
        if not d.enabled or d.backend == "fake":
            return [
                CheckResult("detector", Status.SKIP, f"enabled={d.enabled}, backend={d.backend}")
            ]
        try:
            import onnxruntime  # type: ignore[import-not-found]  # noqa: F401
        except ImportError:
            return [
                CheckResult(
                    "detector",
                    Status.WARN,
                    "onnxruntime is not installed: photos are saved but not tagged",
                    "re-run sudo ./deploy/install.sh (it installs onnxruntime)",
                )
            ]
        model = Path(d.model)
        if not model.is_absolute():
            model = Path(self._s.storage.data_dir) / model
        if not model.is_file():
            return [
                CheckResult(
                    "detector",
                    Status.WARN,
                    f"model {model} not found: photos are saved but not tagged",
                    "run tools/export_yolo.sh on a PC and copy the .onnx file there",
                )
            ]
        size_mb = model.stat().st_size / 1024**2
        return [CheckResult("detector", Status.OK, f"{model} ({size_mb:.1f} MB)")]

    def _check_camera(self) -> list[CheckResult]:
        name = "camera"
        if self._s.camera.backend == "fake":
            return [CheckResult(name, Status.SKIP, "fake camera backend")]
        try:
            infos = self._camera_info()
        except ImportError:
            return [
                CheckResult(
                    name,
                    Status.FAIL,
                    "picamera2 is not importable",
                    "sudo apt install python3-picamera2 and create the venv with "
                    "--system-site-packages",
                )
            ]
        if not infos:
            return [
                CheckResult(
                    name,
                    Status.FAIL,
                    "no camera detected",
                    "no camera detected: check the ribbon cable (22-pin on Pi 5)",
                )
            ]
        models = ", ".join(str(i.get("Model", "unknown")) for i in infos)
        return [CheckResult(name, Status.OK, f"{len(infos)} camera(s): {models}")]

    def _check_web(self) -> list[CheckResult]:
        host = self._s.web.host
        probe = "127.0.0.1" if host in ("0.0.0.0", "") else "::1" if host == "::" else host
        try:
            with socket.create_connection((probe, self._s.web.port), timeout=self._tcp_timeout):
                listening = True
        except OSError:
            listening = False
        where = f"{host}:{self._s.web.port}"
        if listening:
            return [
                CheckResult(
                    "web port", Status.OK, f"{where}: something is listening (the feeder service?)"
                )
            ]
        return [CheckResult("web port", Status.OK, f"{where}: free")]

    def _check_service(self) -> list[CheckResult]:
        code, out = self._run(["systemctl", "is-active", "feeder"])
        if code in (126, 127):
            return [CheckResult("service", Status.SKIP, "systemctl not available")]
        state = out.strip() or "unknown"
        if state == "active":
            return [
                CheckResult(
                    "service",
                    Status.OK,
                    "feeder service is active",
                    "it holds the serial port and camera: STM/serial checks may fail "
                    "(sudo systemctl stop feeder)",
                )
            ]
        return [
            CheckResult(
                "service",
                Status.WARN,
                f"feeder service is {state}",
                "sudo systemctl enable --now feeder (when setup is complete)",
            )
        ]
