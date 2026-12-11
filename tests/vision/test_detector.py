"""Tests for the object detectors and their pure helpers."""

from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import onnx
import pytest
from onnx import TensorProto, helper, numpy_helper

from feeder.camera.fake_camera import FakeCamera
from feeder.vision.detector import (
    ANIMAL_LABELS,
    COCO_NAMES,
    Detection,
    DetectorError,
    FakeDetector,
    OnnxYoloDetector,
    letterbox,
    nms,
    postprocess,
)

BIRD = COCO_NAMES.index("bird")
SIZE_1080P = (1920, 1080)  # (W, H)


def kwargs(**over):
    base = {
        "scale": 1 / 3,
        "pad": (0, 140),
        "image_size": SIZE_1080P,
        "confidence": 0.35,
        "iou": 0.45,
        "labels": COCO_NAMES,
    }
    base.update(over)
    return base


def output(rows: list[tuple[float, float, float, float, int, float]], n: int = 50) -> np.ndarray:
    """(1, 84, n) output with the given (cx, cy, w, h, class, score) rows."""
    out = np.zeros((1, 4 + len(COCO_NAMES), n), dtype=np.float32)
    for i, (cx, cy, w, h, cls, score) in enumerate(rows):
        out[0, :4, i] = (cx, cy, w, h)
        out[0, 4 + cls, i] = score
    return out


# Letterbox box x 272..368, y 288..352 -> image x 816..1104, y 444..636 of 1920x1080.
BIRD_ROW = (320, 320, 96, 64, BIRD, 0.8)
BIRD_BOX = (816 / 1920, 444 / 1080, 1104 / 1920, 636 / 1080)


def test_constants() -> None:
    assert len(COCO_NAMES) == 80
    assert COCO_NAMES[0] == "person" and COCO_NAMES[14] == "bird" and COCO_NAMES[-1] == "toothbrush"
    assert "bird" in ANIMAL_LABELS and set(COCO_NAMES) >= ANIMAL_LABELS


def test_detection_to_dict() -> None:
    d = Detection("bird", 14, 0.87654, (0.123456, 0.2, 0.3, 0.4))
    assert d.to_dict() == {"label": "bird", "score": 0.877, "box": [0.1235, 0.2, 0.3, 0.4]}


def test_nms_suppresses_overlap_and_orders() -> None:
    boxes = np.array([[0, 0, 10, 10], [1, 1, 11, 11], [50, 50, 60, 60], [100, 0, 110, 10]], float)
    scores = np.array([0.6, 0.9, 0.7, 0.8])
    assert nms(boxes, scores, 0.45) == [1, 3, 2]


def test_nms_empty() -> None:
    assert nms(np.zeros((0, 4)), np.zeros(0), 0.5) == []


def test_letterbox_1080p() -> None:
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    img[:, :, 0] = 200
    padded, scale, pad = letterbox(img, (640, 640))
    assert padded.shape == (640, 640, 3) and padded.dtype == np.uint8
    assert scale == pytest.approx(1 / 3)
    assert pad == (0, 140)
    assert (padded[:140] == 114).all() and (padded[500:] == 114).all()
    assert (padded[140:500, :, 0] == 200).all() and (padded[140:500, :, 1] == 0).all()


def test_letterbox_places_pixels() -> None:
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    img[540:, 960:] = (1, 2, 3)  # bottom-right quadrant
    padded, _, _ = letterbox(img, (640, 640))
    assert tuple(padded[400, 500]) == (1, 2, 3)
    assert tuple(padded[200, 100]) == (0, 0, 0)


@pytest.mark.parametrize("transpose", [False, True])
def test_postprocess_bird_maps_back(transpose: bool) -> None:
    out = output([BIRD_ROW])
    if transpose:
        out = out.transpose(0, 2, 1)
    dets = postprocess(out, **kwargs())
    assert len(dets) == 1
    d = dets[0]
    assert d.label == "bird" and d.class_id == BIRD and d.score == pytest.approx(0.8)
    assert d.box == pytest.approx(BIRD_BOX, abs=1e-5)


def test_postprocess_drops_low_confidence_and_empty() -> None:
    assert postprocess(output([(320, 320, 96, 64, BIRD, 0.2)]), **kwargs()) == []
    assert postprocess(output([]), **kwargs()) == []
    assert postprocess(np.zeros((1, 84, 0), np.float32), **kwargs()) == []


def test_postprocess_same_class_merged_different_class_kept() -> None:
    same = output([BIRD_ROW, (322, 320, 96, 64, BIRD, 0.6)])
    assert len(postprocess(same, **kwargs())) == 1
    cat = COCO_NAMES.index("cat")
    diff = output([BIRD_ROW, (322, 320, 96, 64, cat, 0.6)])
    dets = postprocess(diff, **kwargs())
    assert [d.label for d in dets] == ["bird", "cat"]


def test_postprocess_clips_to_image_and_custom_labels() -> None:
    dets = postprocess(output([(5, 150, 100, 40, BIRD, 0.9)]), **kwargs())
    assert dets[0].box[0] == 0.0 and dets[0].box[1] == 0.0
    labels = ["a"] * 79 + ["z"]
    dets = postprocess(output([(320, 320, 96, 64, 79, 0.9)]), **kwargs(labels=labels))
    assert dets[0].label == "z"


def test_postprocess_rejects_bad_shapes() -> None:
    with pytest.raises(DetectorError):
        postprocess(np.zeros((84, 10), np.float32), **kwargs())
    with pytest.raises(DetectorError):
        postprocess(np.zeros((1, 85, 10), np.float32), **kwargs())


def make_model(path: Path, out_shape: list[int], rows: np.ndarray | None) -> Path:
    const = rows if rows is not None else np.zeros(out_shape, np.float32)
    nodes = [
        helper.make_node("Constant", [], ["c"], value=numpy_helper.from_array(const)),
        helper.make_node("ReduceSum", ["images"], ["s"], keepdims=0),
        helper.make_node("Constant", [], ["zero"], value=numpy_helper.from_array(np.float32(0))),
        helper.make_node("Mul", ["s", "zero"], ["z"]),
        helper.make_node("Add", ["c", "z"], ["output0"]),
    ]
    graph = helper.make_graph(
        nodes,
        "tiny",
        [helper.make_tensor_value_info("images", TensorProto.FLOAT, [1, 3, 640, 640])],
        [helper.make_tensor_value_info("output0", TensorProto.FLOAT, out_shape)],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    model.ir_version = 8
    onnx.save(model, str(path))
    return path


@pytest.fixture
def tiny_model(tmp_path: Path) -> Path:
    return make_model(tmp_path / "tiny.onnx", [1, 84, 8400], output([BIRD_ROW], n=8400))


def test_onnx_detector_end_to_end(tiny_model: Path) -> None:
    det = OnnxYoloDetector(tiny_model, threads=1)
    assert det.name == "onnx:tiny.onnx"
    img = np.random.default_rng(0).integers(0, 256, (1080, 1920, 3), dtype=np.uint8)
    dets = det.detect(img)
    assert len(dets) == 1 and dets[0].label == "bird"
    assert dets[0].box == pytest.approx(BIRD_BOX, abs=1e-5)
    assert det.detect(img, order="RGB")[0].label == "bird"


def test_onnx_detector_fast(tiny_model: Path) -> None:
    det = OnnxYoloDetector(tiny_model)
    img = np.zeros((1080, 1920, 3), dtype=np.uint8)
    det.detect(img)
    start = time.perf_counter()
    det.detect(img)
    assert time.perf_counter() - start < 1.0


def test_onnx_detector_errors(tmp_path: Path) -> None:
    with pytest.raises(DetectorError, match="not found"):
        OnnxYoloDetector(tmp_path / "missing.onnx")
    rank2 = make_model(tmp_path / "rank2.onnx", [84, 8400], None)
    with pytest.raises(DetectorError, match="unsupported"):
        OnnxYoloDetector(rank2)
    odd = make_model(tmp_path / "odd.onnx", [1, 85, 8400], None)
    with pytest.raises(DetectorError, match="unsupported"):
        OnnxYoloDetector(odd)


def fake_frame() -> np.ndarray:
    cam = FakeCamera((640, 360), (320, 180))
    cam.open()
    return cam.capture().main


def test_fake_detector_finds_square() -> None:
    frame = fake_frame()
    mask = (frame[:, :, 0] == 60) & (frame[:, :, 1] == 255) & (frame[:, :, 2] == 255)
    ys, xs = np.nonzero(mask)
    dets = FakeDetector().detect(frame)
    assert len(dets) == 1 and dets[0].label == "bird" and dets[0].score == 0.9
    x0, y0, x1, y1 = dets[0].box
    assert x0 <= xs.min() / 640 and x1 >= (xs.max() + 1) / 640
    assert y0 <= ys.min() / 360 and y1 >= (ys.max() + 1) / 360
    assert FakeDetector().name == "fake"


def test_fake_detector_empty_and_rgb() -> None:
    assert FakeDetector().detect(np.full((360, 640, 3), 128, np.uint8)) == []
    frame = fake_frame()
    bgr = FakeDetector().detect(frame)
    rgb = FakeDetector().detect(np.ascontiguousarray(frame[:, :, ::-1]), order="RGB")
    assert rgb == bgr
