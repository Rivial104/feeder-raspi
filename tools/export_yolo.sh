#!/usr/bin/env bash
# Export YOLO11n (COCO) to ONNX for the feeder's bird detector.
#
# Run this on your PC (not on the Pi). It creates a temporary virtualenv, installs
# ultralytics, exports yolo11n to ONNX at imgsz=640, copies the result to the current
# directory and prints the commands that put it on the Pi at
# /var/lib/feeder/models/yolo11n.onnx (owned by user "feeder").
#
# Usage: tools/export_yolo.sh [PI_HOST]     (default PI_HOST: adhms-uav1)
set -euo pipefail

PI_HOST="${1:-adhms-uav1}"
DEST="$PWD/yolo11n.onnx"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

python3 -m venv "$WORK/venv"
# shellcheck disable=SC1091
source "$WORK/venv/bin/activate"
pip install --quiet --upgrade pip
# CPU-only PyTorch first: the default Linux wheel pulls CUDA (several GB), not needed to export.
pip install --quiet torch torchvision --index-url https://download.pytorch.org/whl/cpu
pip install --quiet ultralytics onnx

cd "$WORK"
yolo export model=yolo11n.pt format=onnx imgsz=640
cp "$WORK/yolo11n.onnx" "$DEST"

echo
echo "Exported: $DEST"
echo
echo "Install on the Pi:"
echo "  scp '$DEST' ${PI_HOST}:/tmp/yolo11n.onnx"
echo "  ssh -t ${PI_HOST} 'sudo install -d -o feeder -g feeder /var/lib/feeder/models && \\"
echo "    sudo install -o feeder -g feeder -m 644 /tmp/yolo11n.onnx /var/lib/feeder/models/yolo11n.onnx && \\"
echo "    rm /tmp/yolo11n.onnx'"
