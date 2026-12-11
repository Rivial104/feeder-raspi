"""/api/captures, /captures/<id>.jpg and the capture pause endpoints (TestClient)."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from feeder.settings import CaptureSettings
from feeder.vision.capture import CaptureService
from feeder.vision.motion import MotionDetector
from feeder.vision.store import CaptureStore
from feeder.web.server import WebContext, create_app
from tests.support import ConsoleRig

NOW = time.time()


@pytest.fixture
def rig(tmp_path):
    return ConsoleRig(tmp_path)


@pytest.fixture
def service(tmp_path):
    store = CaptureStore(tmp_path / "caps", max_bytes=10_000_000)
    store.open()
    for i in range(5):
        store.add(
            b"\xff\xd8photo%d\xff\xd9" % i,
            b"\xff\xd8thumb%d\xff\xd9" % i,
            ts=NOW - 100 + i,
            event_id=1 + i // 3,
            score=0.0123,
            bbox=None,
            width=64,
            height=36,
        )
    yield CaptureService(store, MotionDetector(), CaptureSettings(), events=None)
    store.close()


def make_client(rig, captures) -> TestClient:
    ctx = WebContext(
        service=rig.service,
        console=rig.console,
        bus=rig.bus,
        events=rig.events,
        captures=captures,
    )
    return TestClient(create_app(ctx))


@pytest.fixture
def client(rig, service):
    return make_client(rig, service)


def test_list_newest_first_with_stats_and_paused(client):
    data = client.get("/api/captures").json()
    assert [c["id"] for c in data["captures"]] == [5, 4, 3, 2, 1]
    assert data["captures"][0]["url"] == "/captures/5.jpg"
    assert data["captures"][0]["thumb_url"] == "/captures/5/thumb.jpg"
    assert data["stats"]["count"] == 5
    assert data["paused"] is False


def test_paging_with_limit_and_before(client):
    first = client.get("/api/captures?limit=2").json()["captures"]
    assert [c["id"] for c in first] == [5, 4]
    second = client.get(f"/api/captures?limit=2&before={first[-1]['id']}").json()["captures"]
    assert [c["id"] for c in second] == [3, 2]
    rest = client.get("/api/captures?before=2").json()["captures"]
    assert [c["id"] for c in rest] == [1]


@pytest.mark.parametrize("query", ["limit=0", "limit=201", "limit=x", "before=0", "before=x"])
def test_list_validates_query(client, query):
    assert client.get(f"/api/captures?{query}").status_code == 422


def test_photo_and_thumb(client):
    photo = client.get("/captures/3.jpg")
    assert photo.status_code == 200
    assert photo.content == b"\xff\xd8photo2\xff\xd9"
    assert photo.headers["content-type"] == "image/jpeg"
    assert photo.headers["cache-control"] == "private, max-age=31536000, immutable"
    thumb = client.get("/captures/3/thumb.jpg")
    assert thumb.content == b"\xff\xd8thumb2\xff\xd9"
    assert thumb.headers["content-type"] == "image/jpeg"
    assert thumb.headers["cache-control"] == "private, max-age=31536000, immutable"


@pytest.mark.parametrize("path", ["/captures/99.jpg", "/captures/99/thumb.jpg"])
def test_unknown_id_is_404(client, path):
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("name", ["abc", "..", "-1", "1%2F..%2F..%2Fetc%2Fpasswd"])
def test_non_numeric_id_is_404(client, name):
    assert client.get(f"/captures/{name}.jpg").status_code == 404
    assert client.get(f"/captures/{name}/thumb.jpg").status_code == 404


def test_missing_file_is_404(client, service):
    capture = service.store.get(2)
    service.store.file_path(capture).unlink()
    assert client.get("/captures/2.jpg").status_code == 404
    assert client.get("/captures/2/thumb.jpg").status_code == 200


def test_disabled_returns_503(rig):
    client = make_client(rig, None)
    for method, path in [
        ("get", "/api/captures"),
        ("get", "/captures/1.jpg"),
        ("get", "/captures/1/thumb.jpg"),
        ("post", "/api/captures/pause"),
        ("post", "/api/captures/resume"),
    ]:
        response = getattr(client, method)(path)
        assert response.status_code == 503, path
        assert response.json() == {"detail": "captures are disabled"}


def test_pause_and_resume_log_actor(client, service, rig):
    headers = {"Tailscale-User-Login": "alice@example.com"}
    assert client.post("/api/captures/pause", headers=headers).json() == {"paused": True}
    assert service.paused is True
    assert client.get("/api/captures").json()["paused"] is True
    assert client.post("/api/captures/resume", headers=headers).json() == {"paused": False}
    assert service.paused is False
    entries = [e for e in rig.events.recent() if e.source == "capture"]
    assert [e.actor for e in entries] == ["alice@example.com"] * 2
    assert "paused" in entries[0].message
    assert "resumed" in entries[1].message


def test_state_contains_captures(client, service):
    state = client.get("/api/state").json()
    assert state["captures"]["enabled"] is True
    assert state["captures"]["store"]["count"] == 5


def test_state_without_captures(rig):
    assert make_client(rig, None).get("/api/state").json()["captures"] == {"enabled": False}


def det(label, box=(0.1, 0.2, 0.5, 0.6), score=0.87):
    return {"label": label, "score": score, "box": list(box)}


@pytest.fixture
def tagged(service):
    store = service.store
    store.set_detections(5, [det("bird"), det("bird", score=0.5)])
    store.set_detections(4, [det("cat")])
    store.set_detections(3, [det("person")])
    store.set_detections(2, [det("bird")])
    return service


def ids(client, query=""):
    data = client.get(f"/api/captures?{query}").json()
    return [c["id"] for c in data["captures"]]


def test_filter_default_all(client, tagged):
    data = client.get("/api/captures").json()
    assert data["filter"] == "all"
    assert [c["id"] for c in data["captures"]] == [5, 4, 3, 2, 1]
    first = data["captures"][0]
    assert first["analyzed"] is True
    assert first["detections"][0]["box"] == [0.1, 0.2, 0.5, 0.6]
    assert data["captures"][-1]["analyzed"] is False


def test_filter_birds_animals_label(client, tagged):
    assert ids(client, "filter=birds") == [5, 2]
    assert ids(client, "filter=animals") == [5, 4, 2]
    assert ids(client, "filter=person") == [3]
    assert ids(client, "filter=cat") == [4]
    assert client.get("/api/captures?filter=birds").json()["filter"] == "birds"


def test_filter_paging(client, tagged):
    assert ids(client, "filter=birds&limit=1") == [5]
    assert ids(client, "filter=birds&limit=1&before=5") == [2]
    assert ids(client, "filter=birds&before=2") == []
    assert ids(client, "filter=animals&before=5") == [4, 2]


@pytest.mark.parametrize("value", ["Bird", "bird1", "a_b", "", "x" * 41, "bird;drop"])
def test_filter_invalid(client, value):
    assert client.get("/api/captures", params={"filter": value}).status_code == 422


def test_response_has_detector_info(client):
    assert client.get("/api/captures").json()["detector"] == {"enabled": False}
