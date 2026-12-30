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


# ---- /api/stats ----------------------------------------------------------------------------


def _local(days_ago: int, hour: int, minute: int = 0) -> float:
    from datetime import datetime, timedelta

    day = datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (day - timedelta(days=days_ago)).timestamp()


def _seed(store, ts, event_id, *labels):
    cap = store.add(b"p", b"t", ts=ts, event_id=event_id, score=0.1, bbox=None, width=1, height=1)
    store.set_detections(cap.id, [{"label": x, "score": 0.9, "box": (0, 0, 1, 1)} for x in labels])


@pytest.fixture
def stats_client(rig, tmp_path):
    store = CaptureStore(tmp_path / "stats", max_bytes=10_000_000)
    store.open()
    _seed(store, _local(1, 8, 5), 1, "bird")
    _seed(store, _local(1, 8, 6), 1, "bird")
    _seed(store, _local(0, 8, 10), 2, "bird")
    _seed(store, _local(0, 13, 10), 3, "bird")
    _seed(store, _local(0, 13, 20), 3, "bird")
    _seed(store, _local(0, 13, 30), 3, "bird")
    _seed(store, _local(0, 9, 0), 4, "cat")
    _seed(store, _local(30, 8, 0), 5, "bird")  # outside a 14 day window
    svc = CaptureService(store, MotionDetector(), CaptureSettings(), events=None)
    yield make_client(rig, svc)
    store.close()


def test_stats_shape_and_counts(stats_client):
    data = stats_client.get("/api/stats").json()
    assert data["label"] == "bird" and data["days"] == 14
    assert len(data["daily"]) == 14 and len(data["hourly"]) == 24
    assert [h["hour"] for h in data["hourly"]] == list(range(24))
    assert data["daily"][-1] == {"date": data["daily"][-1]["date"], "visits": 2, "photos": 4}
    assert data["daily"][-2]["visits"] == 1 and data["daily"][-2]["photos"] == 2
    assert [d["visits"] for d in data["daily"][:-2]] == [0] * 12
    dates = [d["date"] for d in data["daily"]]
    assert dates == sorted(dates) and dates[-1] == __import__("datetime").date.today().isoformat()
    assert data["hourly"][8]["visits"] == 2 and data["hourly"][13]["visits"] == 1
    assert sum(h["visits"] for h in data["hourly"]) == 3
    assert data["total_visits"] == 3 and data["today"] == 2
    assert data["busiest_hour"] == 8
    assert data["feed_times"] == ["08:00", "13:00", "18:00"]


def test_stats_window_and_days(stats_client):
    data = stats_client.get("/api/stats?days=1").json()
    assert len(data["daily"]) == 1 and data["total_visits"] == 2
    wide = stats_client.get("/api/stats?days=90").json()
    assert len(wide["daily"]) == 90 and wide["total_visits"] == 4


def test_stats_labels(stats_client):
    assert stats_client.get("/api/stats?label=cat").json()["total_visits"] == 1
    animals = stats_client.get("/api/stats?label=animals").json()
    assert animals["label"] == "animals" and animals["total_visits"] == 4
    assert stats_client.get("/api/stats?label=dog").json()["busiest_hour"] is None


def test_stats_busiest_tie_earliest_and_empty(rig, tmp_path):
    store = CaptureStore(tmp_path / "tie", max_bytes=10_000_000)
    store.open()
    client = make_client(rig, CaptureService(store, MotionDetector(), CaptureSettings()))
    empty = client.get("/api/stats").json()
    assert empty["busiest_hour"] is None and empty["total_visits"] == 0 and empty["today"] == 0
    assert all(d["visits"] == 0 for d in empty["daily"])
    _seed(store, _local(0, 15), 1, "bird")
    _seed(store, _local(0, 7), 2, "bird")
    assert client.get("/api/stats").json()["busiest_hour"] == 7
    store.close()


@pytest.mark.parametrize(
    "query", ["days=0", "days=91", "days=x", "label=Bird", "label=a%2Fb", "label="]
)
def test_stats_validates_query(stats_client, query):
    assert stats_client.get(f"/api/stats?{query}").status_code == 422


def test_stats_disabled(rig):
    resp = make_client(rig, None).get("/api/stats")
    assert resp.status_code == 503 and resp.json() == {"detail": "captures are disabled"}


# --- species labelling -------------------------------------------------------------------

import io  # noqa: E402
import zipfile  # noqa: E402

import numpy as np  # noqa: E402
import simplejpeg  # noqa: E402

BOX = [0.25, 0.25, 0.5, 0.5]


@pytest.fixture
def photo_service(tmp_path):
    store = CaptureStore(tmp_path / "caps", max_bytes=10_000_000)
    store.open()
    img = np.full((200, 400, 3), 128, dtype=np.uint8)
    jpeg = bytes(simplejpeg.encode_jpeg(img, quality=90, colorspace="BGR"))
    for i in range(3):
        cap = store.add(
            jpeg, b"t", ts=NOW + i, event_id=i + 1, score=0.1, bbox=None, width=400, height=200
        )
        store.set_detections(cap.id, [{"label": "bird", "score": 0.9, "box": BOX}])
    yield CaptureService(store, MotionDetector(), CaptureSettings(), events=None)
    store.close()


@pytest.fixture
def pclient(rig, photo_service):
    return make_client(rig, photo_service)


def test_species_list(client):
    from feeder.vision.species import SPECIES

    data = client.get("/api/species").json()
    assert data["species"] == [s.to_dict() for s in SPECIES]
    assert data["species"][0]["id"] == "cygnus_olor"


def test_put_labels_happy_path_and_actor(pclient, rig):
    headers = {"Tailscale-User-Login": "alice@example.com"}
    body = {
        "labels": [
            {"box": BOX, "species": "parus_major"},
            {"box": BOX, "species": "erithacus_rubecula"},
        ]
    }
    r = pclient.put("/api/captures/2/labels", json=body, headers=headers)
    assert r.status_code == 200
    data = r.json()
    assert data["id"] == 2 and data["detections"][0]["label"] == "bird"
    assert [lb["species"] for lb in data["labels"]] == ["parus_major", "erithacus_rubecula"]
    assert data["labels"][0]["author"] == "alice@example.com"
    listed = pclient.get("/api/captures").json()["captures"]
    assert [len(c["labels"]) for c in listed] == [0, 2, 0]
    entry = [e for e in rig.events.recent() if e.source == "labels"][0]
    assert entry.actor == "alice@example.com"
    assert entry.message == "capture 2: parus_major, erithacus_rubecula"
    cleared = pclient.put("/api/captures/2/labels", json={"labels": []}).json()
    assert cleared["labels"] == []


@pytest.mark.parametrize(
    "item",
    [
        {"box": BOX, "species": "dodo"},
        {"box": [0.1, 0.1, 1.2, 0.5], "species": "garrulus_glandarius"},
        {"box": [-0.1, 0.1, 0.5, 0.5], "species": "garrulus_glandarius"},
        {"box": [0.5, 0.1, 0.5, 0.5], "species": "garrulus_glandarius"},
        {"box": [0.1, 0.5, 0.5, 0.4], "species": "garrulus_glandarius"},
        {"box": [0.1, 0.1, 0.5], "species": "garrulus_glandarius"},
    ],
)
def test_put_labels_invalid(pclient, item):
    assert pclient.put("/api/captures/1/labels", json={"labels": [item]}).status_code == 422
    assert pclient.get("/api/captures").json()["captures"][-1]["labels"] == []


def test_put_labels_unknown_capture_and_disabled(pclient, rig):
    body = {"labels": [{"box": BOX, "species": "garrulus_glandarius"}]}
    assert pclient.put("/api/captures/99/labels", json=body).status_code == 404
    off = make_client(rig, None)
    assert off.put("/api/captures/1/labels", json=body).status_code == 503
    assert off.get("/api/labels").status_code == 503
    assert off.get("/api/dataset.zip").status_code == 503


def test_filter_unlabeled_and_summary(pclient):
    pclient.put(
        "/api/captures/2/labels", json={"labels": [{"box": BOX, "species": "garrulus_glandarius"}]}
    )
    data = pclient.get("/api/captures?filter=unlabeled").json()
    assert [c["id"] for c in data["captures"]] == [3, 1]
    assert data["filter"] == "unlabeled"
    page = pclient.get("/api/captures?filter=unlabeled&before=3").json()["captures"]
    assert [c["id"] for c in page] == [1]
    assert pclient.get("/api/labels").json() == {
        "labeled_captures": 1,
        "per_species": {"garrulus_glandarius": 1},
        "photos_per_species": {"garrulus_glandarius": 1},
        "unlabeled_birds": 2,
    }


def test_filter_species(pclient):
    jay = {"box": BOX, "species": "garrulus_glandarius"}
    tit = {"box": BOX, "species": "parus_major"}
    pclient.put("/api/captures/1/labels", json={"labels": [jay]})
    pclient.put("/api/captures/2/labels", json={"labels": [tit, jay]})
    pclient.put("/api/captures/3/labels", json={"labels": [tit]})
    data = pclient.get("/api/captures?species=garrulus_glandarius").json()
    assert [c["id"] for c in data["captures"]] == [2, 1]
    assert data["species"] == "garrulus_glandarius"
    page = pclient.get("/api/captures?species=parus_major&limit=1&before=3").json()
    assert [c["id"] for c in page["captures"]] == [2]
    assert pclient.get("/api/captures?species=erithacus_rubecula").json()["captures"] == []
    assert pclient.get("/api/labels").json()["photos_per_species"] == {
        "garrulus_glandarius": 2,
        "parus_major": 2,
    }


@pytest.mark.parametrize("value", ["dodo", "Parus_major", "a%2Fb", ""])
def test_filter_species_invalid(pclient, value):
    assert pclient.get(f"/api/captures?species={value}").status_code == 422


def test_dataset_zip(pclient, photo_service):
    assert pclient.get("/api/dataset.zip").status_code == 404
    assert pclient.get("/api/dataset.zip").json() == {"detail": "no labels yet"}
    headers = {"Tailscale-User-Login": "alice@example.com"}
    pclient.put(
        "/api/captures/1/labels",
        json={"labels": [{"box": [0.0, 0.0, 0.5, 0.5], "species": "garrulus_glandarius"}]},
        headers=headers,
    )
    pclient.put(
        "/api/captures/2/labels", json={"labels": [{"box": BOX, "species": "erithacus_rubecula"}]}
    )
    pclient.put(
        "/api/captures/3/labels", json={"labels": [{"box": BOX, "species": "erithacus_rubecula"}]}
    )
    photo_service.store.file_path(photo_service.store.get(3)).unlink()  # missing file: skipped
    r = pclient.get("/api/dataset.zip")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert r.headers["content-disposition"].startswith('attachment; filename="feeder-dataset-')
    assert r.headers["content-disposition"].endswith('.zip"')
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    assert sorted(zf.namelist()) == [
        "erithacus_rubecula/2-1.jpg",
        "garrulus_glandarius/1-1.jpg",
        "labels.csv",
    ]
    jay = simplejpeg.decode_jpeg(zf.read("garrulus_glandarius/1-1.jpg"), colorspace="BGR")
    assert jay.shape[:2] == (115, 230)  # 0.5 + 15% margin on one side, clipped at the corner
    robin = simplejpeg.decode_jpeg(zf.read("erithacus_rubecula/2-1.jpg"), colorspace="BGR")
    assert abs(robin.shape[0] - 0.25 * 1.3 * 200) <= 2
    assert abs(robin.shape[1] - 0.25 * 1.3 * 400) <= 2
    rows = zf.read("labels.csv").decode().splitlines()
    assert rows[0] == "file,species,capture_id,time,x0,y0,x1,y1,author"
    assert len(rows) == 3
    assert rows[1].startswith("garrulus_glandarius/1-1.jpg,garrulus_glandarius,1,")
    assert rows[1].endswith(",alice@example.com")
    assert ",0.2500,0.2500,0.5000,0.5000," in rows[2]


def test_favorite_toggle_and_best_filter(client):
    assert client.get("/api/captures?filter=best").json()["captures"] == []
    r = client.put("/api/captures/2/favorite", json={"favorite": True})
    assert r.status_code == 200 and r.json()["favorite"] is True and r.json()["id"] == 2
    client.put("/api/captures/4/favorite", json={"favorite": True})
    best = client.get("/api/captures?filter=best").json()
    assert [c["id"] for c in best["captures"]] == [4, 2]
    assert best["stats"]["favorites"] == 2
    all_items = client.get("/api/captures").json()["captures"]
    favs = {c["id"]: c["favorite"] for c in all_items}
    assert favs == {5: False, 4: True, 3: False, 2: True, 1: False}
    off = client.put("/api/captures/2/favorite", json={"favorite": False}).json()
    assert off["favorite"] is False
    assert [c["id"] for c in client.get("/api/captures?filter=best").json()["captures"]] == [4]


@pytest.mark.parametrize("body", [{}, {"favorite": "maybe"}, {"favorite": [1]}])
def test_favorite_validates_body(client, body):
    assert client.put("/api/captures/1/favorite", json=body).status_code == 422


def test_favorite_unknown_capture(client):
    assert client.put("/api/captures/999/favorite", json={"favorite": True}).status_code == 404
