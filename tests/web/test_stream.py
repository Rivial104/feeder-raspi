"""/stream.mjpg, /snapshot.jpg and the camera part of /api/state (TestClient, sync tests)."""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from feeder.camera.fake_camera import FakeCamera
from feeder.camera.hub import FrameHub
from feeder.camera.preview import MjpegPreview
from feeder.camera.service import CameraService
from feeder.web.server import WebContext, create_app
from tests.support import ConsoleRig

SMALL = {"main_size": (64, 36), "lores_size": (32, 20), "fps": 100.0}


@pytest.fixture
def rig(tmp_path):
    return ConsoleRig(tmp_path)


def make_context(rig, camera=None, preview=None) -> WebContext:
    return WebContext(
        service=rig.service,
        console=rig.console,
        bus=rig.bus,
        events=rig.events,
        camera=camera,
        preview=preview,
    )


@pytest.fixture
def cam(rig) -> Iterator[tuple[TestClient, CameraService, MjpegPreview]]:
    """A client whose app has a running fake camera and preview (started on the app's loop)."""
    hub = FrameHub()
    service = CameraService(FakeCamera(**SMALL), hub, backend="fake", reopen_delay=0.05)
    preview = MjpegPreview(fps=50.0)
    hub.add_sink(preview)
    rig.console.camera = service
    rig.console.preview = preview
    with TestClient(create_app(make_context(rig, service, preview))) as client:
        client.portal.call(preview.start)
        client.portal.call(service.start)
        try:
            yield client, service, preview
        finally:
            client.portal.call(service.stop)
            client.portal.call(preview.stop)


def wait_until(cond, limit: float = 3.0) -> bool:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def test_snapshot(cam):
    client, service, _ = cam
    assert wait_until(lambda: service.hub.frames > 0)
    response = client.get("/snapshot.jpg")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    assert "no-store" in response.headers["cache-control"]
    assert response.content.startswith(b"\xff\xd8")


def test_snapshot_without_preview_is_503(rig):
    with TestClient(create_app(make_context(rig))) as client:
        assert client.get("/snapshot.jpg").status_code == 503
        assert client.get("/stream.mjpg").status_code == 503


def test_stream_delivers_jpeg_parts(cam):
    client, _, preview = cam
    with client.stream("GET", "/stream.mjpg") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("multipart/x-mixed-replace")
        assert "boundary=frame" in response.headers["content-type"]
        assert "no-store" in response.headers["cache-control"]
        buffer = b""
        for chunk in response.iter_bytes():
            buffer += chunk
            if buffer.count(b"--frame") >= 2 and buffer.count(b"\xff\xd9") >= 2:
                break
            assert len(buffer) < 1_000_000, "no frames in the stream"
    parts = buffer.split(b"--frame\r\n")[1:]
    assert len(parts) >= 2
    first = parts[0]
    headers, _, body = first.partition(b"\r\n\r\n")
    assert b"Content-Type: image/jpeg" in headers
    assert body.startswith(b"\xff\xd8")
    length = int(headers.split(b"Content-Length: ")[1].split(b"\r\n")[0])
    assert body[:length].endswith(b"\xff\xd9")
    # the viewer is released once the client has gone
    assert wait_until(lambda: preview.viewers == 0)


def test_state_has_camera(cam):
    client, service, _ = cam
    assert wait_until(lambda: service.hub.frames > 0)
    camera = client.get("/api/state").json()["camera"]
    assert camera["enabled"] is True
    assert camera["running"] is True
    assert camera["frames"] > 0
    assert camera["backend"] == "fake"
    assert "viewers" in camera


def test_state_without_camera(rig):
    with TestClient(create_app(make_context(rig))) as client:
        assert client.get("/api/state").json()["camera"] == {"enabled": False}


def test_camera_command_over_websocket(cam):
    client, service, _ = cam
    assert wait_until(lambda: service.hub.frames > 0)
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "console", "id": 1, "line": "camera"})
        for _ in range(20):
            message = ws.receive_json()
            if message["type"] == "console":
                break
        else:
            raise AssertionError("no console reply")
    text = "\n".join(line["text"] for line in message["lines"])
    assert "fake" in text
    assert "64x36" in text
