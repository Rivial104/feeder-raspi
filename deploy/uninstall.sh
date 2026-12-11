#!/usr/bin/env bash
# Remove the feeder service. Keeps config, data and the user unless --purge.
# Usage: sudo ./deploy/uninstall.sh [--purge]
set -euo pipefail

PURGE=0
for arg in "$@"; do
    case "$arg" in
        --purge) PURGE=1 ;;
        -h | --help)
            echo "Usage: sudo $0 [--purge]"
            echo "  --purge  also remove /etc/feeder, /var/lib/feeder and the 'feeder' user"
            exit 0
            ;;
        *)
            echo "Unknown option: $arg" >&2
            exit 2
            ;;
    esac
done

if [[ $EUID -ne 0 ]]; then
    echo "This script must run as root. Try: sudo $0 $*" >&2
    exit 1
fi

echo "==> Stopping and disabling service"
systemctl stop feeder 2>/dev/null || true
systemctl disable feeder 2>/dev/null || true

echo "==> Removing unit file"
rm -f /etc/systemd/system/feeder.service
systemctl daemon-reload

echo "==> Removing /opt/feeder"
rm -rf /opt/feeder

if [[ $PURGE -eq 1 ]]; then
    echo "==> Purging config, data and user"
    rm -rf /etc/feeder /var/lib/feeder
    if id -u feeder >/dev/null 2>&1; then
        userdel feeder
    fi
else
    echo "==> Kept /etc/feeder, /var/lib/feeder and user 'feeder' (use --purge to remove)"
fi
echo "==> Done"
