#!/usr/bin/env bash
# Install or update the feeder service on a Raspberry Pi (Bookworm, systemd).
# Usage: sudo ./deploy/install.sh [--no-apt] [--no-start] [--recreate-venv]
# Safe to re-run after `git pull`.
set -euo pipefail

APP_USER=feeder
APP_HOME=/var/lib/feeder
OPT_DIR=/opt/feeder
VENV_DIR=$OPT_DIR/venv
CONF_DIR=/etc/feeder
CONF_FILE=$CONF_DIR/feeder.toml
UNIT_DST=/etc/systemd/system/feeder.service

DO_APT=1
DO_START=1
RECREATE_VENV=0

usage() {
    cat <<USAGE
Usage: sudo ./deploy/install.sh [options]

Options:
  --no-apt         do not run apt-get install
  --no-start       install and enable the service but do not (re)start it
  --recreate-venv  delete and recreate $VENV_DIR
  -h, --help       show this help
USAGE
}

for arg in "$@"; do
    case "$arg" in
        --no-apt) DO_APT=0 ;;
        --no-start) DO_START=0 ;;
        --recreate-venv) RECREATE_VENV=1 ;;
        -h | --help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $arg" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ $EUID -ne 0 ]]; then
    echo "This script must run as root. Try: sudo $0 $*" >&2
    exit 1
fi

REPO_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
WARNINGS=()
warn() {
    WARNINGS+=("$1")
    echo "WARNING: $1" >&2
}

echo "==> Repository: $REPO_DIR"

# 1. System packages
if [[ $DO_APT -eq 1 ]]; then
    echo "==> Installing system packages (python3-venv, python3-picamera2)"
    apt-get install -y --no-install-recommends python3-venv python3-picamera2
else
    echo "==> Skipping apt (--no-apt)"
fi

# 2. Service user and groups
echo "==> Service user '$APP_USER'"
if id -u "$APP_USER" >/dev/null 2>&1; then
    echo "    user exists"
else
    useradd --system --home-dir "$APP_HOME" --no-create-home \
        --shell /usr/sbin/nologin "$APP_USER"
    echo "    user created"
fi
for grp in dialout video render gpio; do
    if getent group "$grp" >/dev/null; then
        usermod -aG "$grp" "$APP_USER"
        echo "    added to group $grp"
    else
        echo "    group $grp does not exist, skipped"
    fi
done

# 3. Virtualenv and application
echo "==> Python environment in $VENV_DIR"
mkdir -p "$OPT_DIR"
if [[ $RECREATE_VENV -eq 1 && -d $VENV_DIR ]]; then
    echo "    removing old venv (--recreate-venv)"
    rm -rf "$VENV_DIR"
fi
if [[ ! -x $VENV_DIR/bin/python ]]; then
    # --system-site-packages: picamera2, numpy and simplejpeg come from apt.
    python3 -m venv --system-site-packages "$VENV_DIR"
    echo "    venv created"
else
    echo "    venv exists"
fi
"$VENV_DIR/bin/python" -m pip install --quiet --upgrade pip
# Build from a copy: pip builds in-tree, and running as root would leave root-owned
# build/ and *.egg-info directories in the user's checkout.
BUILD_DIR=$(mktemp -d)
trap 'rm -rf "$BUILD_DIR"' EXIT
tar -C "$REPO_DIR" --exclude=.git --exclude=.venv --exclude=build --exclude='*.egg-info' \
    --exclude=__pycache__ --exclude=data -cf - . | tar -C "$BUILD_DIR" -xf -
"$VENV_DIR/bin/python" -m pip install --upgrade "$BUILD_DIR"
# Same version number after `git pull`: force the new code in (dependencies untouched).
"$VENV_DIR/bin/python" -m pip install --quiet --force-reinstall --no-deps "$BUILD_DIR"
"$VENV_DIR/bin/python" -c "import feeder, fastapi"
echo "    feeder and fastapi import OK"

# Object detector runtime. numpy is pinned to the apt version: a pip numpy in the venv would
# shadow the one Picamera2 and simplejpeg were built against. Optional: failure only warns.
SYS_NUMPY=$(python3 -c 'import numpy; print(numpy.__version__)' 2>/dev/null || true)
CONSTRAINTS=$BUILD_DIR/constraints.txt
if [[ -n $SYS_NUMPY ]]; then
    echo "numpy==$SYS_NUMPY" >"$CONSTRAINTS"
else
    : >"$CONSTRAINTS"
fi
if "$VENV_DIR/bin/python" -m pip install --quiet --upgrade -c "$CONSTRAINTS" "onnxruntime>=1.17"; then
    echo "    onnxruntime installed (numpy kept at ${SYS_NUMPY:-venv default})"
else
    warn "onnxruntime could not be installed: the bird detector stays off (photos are still saved)"
fi

# Model directory for the detector (the model itself: tools/export_yolo.sh on a PC).
install -d -o "$APP_USER" -g "$APP_USER" -m 0755 "$APP_HOME" "$APP_HOME/models"
if [[ ! -f $APP_HOME/models/yolo11n.onnx ]]; then
    warn "no detector model at $APP_HOME/models/yolo11n.onnx: photos are saved but not tagged. Create it on a PC with tools/export_yolo.sh and copy it here."
fi
if ! "$VENV_DIR/bin/python" -c "import picamera2, numpy, simplejpeg" 2>/dev/null; then
    warn "cannot import picamera2/numpy/simplejpeg in the venv (camera will not work). Try: sudo apt install python3-picamera2 and re-run with --recreate-venv"
fi

# 4. Configuration (never overwrite)
echo "==> Configuration $CONF_FILE"
install -d -m 0755 "$CONF_DIR"
if [[ -e $CONF_FILE ]]; then
    echo "    existing config kept"
else
    install -m 0644 "$REPO_DIR/config/feeder.example.toml" "$CONF_FILE"
    echo "    installed example config"
fi

# 5. systemd unit
echo "==> systemd unit $UNIT_DST"
install -m 0644 "$REPO_DIR/deploy/feeder.service" "$UNIT_DST"
systemctl daemon-reload
systemctl enable feeder
if [[ $DO_START -eq 1 ]]; then
    systemctl restart feeder
    for _ in 1 2 3 4 5; do
        systemctl is-active --quiet feeder && break
        sleep 1
    done
    systemctl --no-pager --lines=15 status feeder || true
    if ! systemctl is-active --quiet feeder; then
        warn "service is not active. Check: journalctl -u feeder -e"
    fi
else
    echo "    not started (--no-start)"
fi

# 6. Pre-flight checks (warnings only, boot files are never modified)
echo "==> Pre-flight checks"
if ! grep -qE '^[[:space:]]*dtparam=uart0=on' /boot/firmware/config.txt 2>/dev/null; then
    warn "UART0 not enabled. Add the line 'dtparam=uart0=on' to /boot/firmware/config.txt and reboot."
fi
if grep -qE 'console=(serial0|ttyAMA0)' /boot/firmware/cmdline.txt 2>/dev/null; then
    warn "serial console is enabled in /boot/firmware/cmdline.txt. Remove 'console=serial0,...' / 'console=ttyAMA0,...' (or use raspi-config: Interface > Serial Port > console off) and reboot."
fi
if [[ ! -e /dev/ttyAMA0 ]]; then
    warn "/dev/ttyAMA0 is missing. Enable UART0 (dtparam=uart0=on) and reboot."
fi
if [[ $(timedatectl show -p NTPSynchronized --value 2>/dev/null || true) != yes ]]; then
    warn "clock is not NTP-synchronized. Check 'timedatectl' and network access."
fi
TZ_NOW=$(timedatectl show -p Timezone --value 2>/dev/null || true)
if [[ $TZ_NOW != Europe/Warsaw ]]; then
    echo "NOTE: timezone is '${TZ_NOW:-unknown}', the feeder expects Europe/Warsaw (sudo timedatectl set-timezone Europe/Warsaw)." >&2
fi

# 7. Summary
cat <<SUMMARY

==> Done
  venv:    $VENV_DIR
  config:  $CONF_FILE (restart after editing: sudo systemctl restart feeder)
  data:    $APP_HOME
  unit:    $UNIT_DST
  logs:    journalctl -u feeder -f

Tailscale (app listens on 127.0.0.1:8080):
  sudo tailscale serve --bg 8080
  tailscale serve status
SUMMARY
if [[ ${#WARNINGS[@]} -gt 0 ]]; then
    echo
    echo "${#WARNINGS[@]} warning(s):"
    printf '  - %s\n' "${WARNINGS[@]}"
fi
