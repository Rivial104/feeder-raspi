"""Static checks of the deployment files (nothing is executed on the host)."""

from __future__ import annotations

import configparser
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from feeder.settings import Settings, StorageSettings

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
SCRIPTS = [DEPLOY / "install.sh", DEPLOY / "uninstall.sh"]
UNIT = DEPLOY / "feeder.service"


def _unit() -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    parser.read(UNIT, encoding="utf-8")
    return parser


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash missing")
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_bash_syntax(script: Path) -> None:
    result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck missing")
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_shellcheck(script: Path) -> None:
    result = subprocess.run(["shellcheck", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_scripts_executable(script: Path) -> None:
    assert os.access(script, os.X_OK)


def test_unit_contents() -> None:
    unit = _unit()
    service = unit["Service"]
    assert "-m feeder --config /etc/feeder/feeder.toml" in service["ExecStart"]
    assert service["User"] == "feeder"
    assert service["StateDirectory"] == "feeder"
    assert service["Restart"] == "always"
    assert "PrivateDevices" not in service
    assert "SupplementaryGroups" not in service
    assert service.get("ProtectSystem") != "strict"
    assert unit["Install"]["WantedBy"] == "multi-user.target"


def test_install_script_rules() -> None:
    text = (DEPLOY / "install.sh").read_text(encoding="utf-8")
    assert "--system-site-packages" in text
    assert "[camera]" not in text
    assert "[dev]" not in text
    assert "pip install -e" not in text
    for forbidden in (">> /boot", "tee /boot", "> /boot"):
        assert forbidden not in text
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        assert not ("sed -i" in line and "/boot" in line)


def test_defaults_match_unit_and_example_config() -> None:
    assert StorageSettings().data_dir == Path("/var/lib") / _unit()["Service"]["StateDirectory"]
    settings = Settings.load(ROOT / "config" / "feeder.example.toml")
    assert settings.web.host == "127.0.0.1"


def test_install_builds_from_a_copy_and_forces_reinstall():
    text = (ROOT / "deploy" / "install.sh").read_text()
    assert "mktemp -d" in text
    assert '--force-reinstall --no-deps "$BUILD_DIR"' in text
    assert 'pip install --upgrade "$REPO_DIR"' not in text
