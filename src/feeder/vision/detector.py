"""Object detectors: an ONNX Runtime YOLOv8/YOLO11 wrapper and a fake one for --sim and tests."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

COCO_NAMES: tuple[str, ...] = (
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat",
    "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack",
    "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball",
    "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket",
    "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair",
    "couch", "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse",
    "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink",
    "refrigerator", "book", "clock", "vase", "scissors", "teddy bear", "hair drier",
    "toothbrush",
)  # fmt: skip

ANIMAL_LABELS: frozenset[str] = frozenset(
    {"bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe"}
)

_PAD_VALUE = 114
_DEFAULT_SIZE = 640
_FAKE_MIN_FRACTION = 0.001


@dataclass(frozen=True)
class Detection:
    """One detected object; box is (x0, y0, x1, y1) normalised to 0..1."""

    label: str
    class_id: int
    score: float
    box: tuple[float, float, float, float]

    def to_dict(self) -> dict:
        """JSON-friendly form."""
        return {
            "label": self.label,
            "score": round(self.score, 3),
            "box": [round(v, 4) for v in self.box],
        }


class DetectorError(RuntimeError):
    """The detector cannot be created or the model is unsupported."""


class Detector(ABC):
    """Finds objects in a full-resolution photo."""

    name: str

    @abstractmethod
    def detect(
        self, image: np.ndarray, order: str = "BGR", confidence: float | None = None
    ) -> list[Detection]:
        """Detect objects in an (H, W, 3) uint8 image; result sorted by score, best first."""


def letterbox(
    image_rgb: np.ndarray, size: tuple[int, int]
) -> tuple[np.ndarray, float, tuple[int, int]]:
    """Resize keeping aspect ratio and pad with 114 to size (H, W).

    Returns (padded image, scale, (pad_x, pad_y)).
    """
    out_h, out_w = size
    h, w = image_rgb.shape[:2]
    scale = min(out_w / w, out_h / h)
    new_w = max(1, min(out_w, round(w * scale)))
    new_h = max(1, min(out_h, round(h * scale)))
    ys = np.minimum((np.arange(new_h) + 0.5) / scale, h - 1).astype(np.intp)
    xs = np.minimum((np.arange(new_w) + 0.5) / scale, w - 1).astype(np.intp)
    resized = image_rgb[ys[:, None], xs[None, :]]
    pad_x = (out_w - new_w) // 2
    pad_y = (out_h - new_h) // 2
    canvas = np.full((out_h, out_w, 3), _PAD_VALUE, dtype=np.uint8)
    canvas[pad_y : pad_y + new_h, pad_x : pad_x + new_w] = resized
    return canvas, scale, (pad_x, pad_y)


def nms(boxes: np.ndarray, scores: np.ndarray, iou: float) -> list[int]:
    """Greedy non-maximum suppression on (N, 4) x0y0x1y1 boxes; indices kept, best first."""
    if len(boxes) == 0:
        return []
    boxes = np.asarray(boxes, dtype=np.float32)
    areas = (boxes[:, 2] - boxes[:, 0]).clip(0) * (boxes[:, 3] - boxes[:, 1]).clip(0)
    order = np.argsort(-scores, kind="stable")
    keep: list[int] = []
    while order.size:
        i = int(order[0])
        keep.append(i)
        rest = order[1:]
        if rest.size == 0:
            break
        w = (
            np.minimum(boxes[i, 2], boxes[rest, 2]) - np.maximum(boxes[i, 0], boxes[rest, 0])
        ).clip(0)
        h = (
            np.minimum(boxes[i, 3], boxes[rest, 3]) - np.maximum(boxes[i, 1], boxes[rest, 1])
        ).clip(0)
        inter = w * h
        union = areas[i] + areas[rest] - inter
        overlap = np.divide(inter, union, out=np.zeros_like(inter), where=union > 0)
        order = rest[overlap <= iou]
    return keep


def postprocess(
    output: np.ndarray,
    *,
    scale: float,
    pad: tuple[int, int],
    image_size: tuple[int, int],
    confidence: float,
    iou: float,
    labels: Sequence[str],
) -> list[Detection]:
    """Decode a YOLOv8/11 output (1, 4+nc, N) or (1, N, 4+nc); image_size is (W, H)."""
    out = np.asarray(output)
    if out.ndim != 3 or out.shape[0] != 1:
        raise DetectorError(f"unsupported model output shape {out.shape}")
    return _decode(out[0], scale, pad, image_size, confidence, iou, labels)


def _decode(
    mat: np.ndarray,
    scale: float,
    pad: tuple[int, int],
    image_size: tuple[int, int],
    confidence: float,
    iou: float,
    labels: Sequence[str],
) -> list[Detection]:
    want = 4 + len(labels)
    if mat.shape[0] != want and (mat.shape[1] == want or mat.shape[0] > mat.shape[1]):
        mat = mat.T  # (N, 4+nc) -> (4+nc, N)
    if mat.shape[0] != want:
        raise DetectorError(
            f"model output has {mat.shape[0] - 4} classes, expected {len(labels)} labels"
        )
    if mat.shape[1] == 0:
        return []
    cls_scores = mat[4:]
    class_ids = cls_scores.argmax(axis=0)
    best = cls_scores[class_ids, np.arange(cls_scores.shape[1])]
    sel = best >= confidence
    if not sel.any():
        return []
    cx, cy, w, h = (mat[i][sel].astype(np.float32) for i in range(4))
    class_ids, best = class_ids[sel], best[sel].astype(np.float32)
    boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1)
    boxes[:, [0, 2]] = (boxes[:, [0, 2]] - pad[0]) / scale
    boxes[:, [1, 3]] = (boxes[:, [1, 3]] - pad[1]) / scale
    img_w, img_h = image_size
    boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, img_w) / img_w
    boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, img_h) / img_h

    kept: list[int] = []
    for cid in np.unique(class_ids):
        idx = np.flatnonzero(class_ids == cid)
        kept.extend(int(idx[k]) for k in nms(boxes[idx], best[idx], iou))
    kept.sort(key=lambda i: -best[i])
    return [
        Detection(
            label=labels[int(class_ids[i])],
            class_id=int(class_ids[i]),
            score=float(best[i]),
            box=tuple(float(v) for v in boxes[i]),  # type: ignore[arg-type]
        )
        for i in kept
    ]


def _to_rgb(image: np.ndarray, order: str) -> np.ndarray:
    if image.ndim != 3 or image.shape[2] != 3:
        raise DetectorError(f"expected an (H, W, 3) image, got shape {image.shape}")
    if order == "BGR":
        return image[:, :, ::-1]
    if order == "RGB":
        return image
    raise DetectorError(f"unknown channel order {order!r}")


class OnnxYoloDetector(Detector):
    """Ultralytics YOLOv8/YOLO11 exported to ONNX, run with onnxruntime on the CPU."""

    def __init__(
        self,
        model_path: Path,
        *,
        confidence: float = 0.25,
        iou: float = 0.45,
        threads: int = 2,
        labels: Sequence[str] = COCO_NAMES,
    ) -> None:
        try:
            import onnxruntime as ort
        except ImportError as exc:
            raise DetectorError("onnxruntime is not installed: pip install onnxruntime") from exc
        model_path = Path(model_path)
        if not model_path.is_file():
            raise DetectorError(f"model file not found: {model_path}")
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        try:
            self._session = ort.InferenceSession(
                str(model_path), sess_options=options, providers=["CPUExecutionProvider"]
            )
        except Exception as exc:  # onnxruntime raises various types for bad models
            raise DetectorError(f"cannot load model {model_path}: {exc}") from exc
        self.name = f"onnx:{model_path.name}"
        self._confidence = confidence
        self._iou = iou
        self._labels = tuple(labels)
        inp = self._session.get_inputs()[0]
        self._input_name = inp.name
        shape = inp.shape
        if len(shape) != 4:
            raise DetectorError(f"unsupported model input shape {shape}")
        h, w = (d if isinstance(d, int) and d > 0 else _DEFAULT_SIZE for d in shape[2:])
        self._size = (h, w)
        out_shape = self._session.get_outputs()[0].shape
        if len(out_shape) != 3:
            raise DetectorError(f"unsupported model output shape {out_shape}")
        want = 4 + len(self._labels)
        dims = [d for d in out_shape[1:] if isinstance(d, int)]
        if len(dims) == 2 and want not in dims:
            raise DetectorError(
                f"unsupported model output shape {out_shape}: expected {want} rows (YOLOv8/11)"
            )

    def detect(
        self, image: np.ndarray, order: str = "BGR", confidence: float | None = None
    ) -> list[Detection]:
        """Run the model on one image and return detections, best first."""
        rgb = _to_rgb(image, order)
        height, width = rgb.shape[:2]
        padded, scale, pad = letterbox(rgb, self._size)
        blob = padded.transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        output = self._session.run(None, {self._input_name: np.ascontiguousarray(blob)})[0]
        return postprocess(
            output,
            scale=scale,
            pad=pad,
            image_size=(width, height),
            confidence=self._confidence if confidence is None else confidence,
            iou=self._iou,
            labels=self._labels,
        )


class FakeDetector(Detector):
    """Finds the fake camera's bright yellow square and reports it as a bird."""

    name = "fake"

    def detect(
        self, image: np.ndarray, order: str = "BGR", confidence: float | None = None
    ) -> list[Detection]:
        """Return one "bird" around the yellow square, or [] when it is not visible."""
        bgr = np.asarray(_to_rgb(image, order))[:, :, ::-1]
        mask = (bgr[:, :, 0] < 120) & (bgr[:, :, 1] > 200) & (bgr[:, :, 2] > 200)
        if mask.sum() < _FAKE_MIN_FRACTION * mask.size:
            return []
        # Robust extent: ignore rows/columns with only a few stray pixels (JPEG ringing on the
        # edges of the yellow colour bar), keep those with a real share of the square.
        rows, cols = mask.sum(axis=1), mask.sum(axis=0)
        ys = np.flatnonzero(rows >= 0.3 * rows.max())
        xs = np.flatnonzero(cols >= 0.3 * cols.max())
        h, w = mask.shape
        box = (
            float(xs[0]) / w,
            float(ys[0]) / h,
            float(xs[-1] + 1) / w,
            float(ys[-1] + 1) / h,
        )
        return [Detection("bird", COCO_NAMES.index("bird"), 0.9, box)]
