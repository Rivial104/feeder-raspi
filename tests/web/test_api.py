"""REST API tests against a real service stack with a fake link."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient

from feeder.domain.config_store import ConfigStore
from feeder.link.stm_link import Outcome
from feeder.web.server import WebContext, create_app
from tests.support import ConsoleRig

IDENT = {"Tailscale-User-Login": "ann@example.com"}


def make(tmp_path, trust=True):
    rig = ConsoleRig(tmp_path)
    ctx = WebContext(
        service=rig.service,
        console=rig.console,
        bus=rig.bus,
        events=rig.events,
        trust_identity_headers=trust,
    )
    return rig, TestClient(create_app(ctx))


@pytest.fixture
def env(tmp_path):
    return make(tmp_path)


def persisted(rig):
    return ConfigStore(rig.store._path, rig.bus).load().to_dict()


def test_state(env):
    rig, client = env
    r = client.get("/api/state")
    assert r.status_code == 200
    assert "link" in r.json()


def test_get_config(env):
    _, client = env
    assert client.get("/api/config").json() == {
        "feed_times": ["08:00", "13:00", "18:00"],
        "revolution": 1.5,
    }


def test_put_times(env):
    rig, client = env
    r = client.put("/api/config", json={"feed_times": ["07:00", "12:30", "19:15"]})
    assert r.status_code == 200
    assert r.json() == {
        "config": {"feed_times": ["07:00", "12:30", "19:15"], "revolution": 1.5},
        "warnings": [],
    }
    assert rig.store.current.to_dict()["feed_times"] == ["07:00", "12:30", "19:15"]
    assert persisted(rig)["feed_times"] == ["07:00", "12:30", "19:15"]


def test_put_duplicate_times_warns(env):
    _, client = env
    r = client.put("/api/config", json={"feed_times": ["07:00", "07:00", "19:00"]})
    assert r.status_code == 200
    assert any("share a time" in w for w in r.json()["warnings"])


def test_put_revolution(env):
    rig, client = env
    r = client.put("/api/config", json={"revolution": 2.0})
    assert r.status_code == 200
    assert r.json()["config"]["revolution"] == 2.0
    assert rig.store.current.revolution == 2.0


def test_put_both(env):
    rig, client = env
    r = client.put("/api/config", json={"feed_times": ["06:00", "12:00", "18:00"], "revolution": 3})
    assert r.status_code == 200
    assert rig.store.current.to_dict() == {
        "feed_times": ["06:00", "12:00", "18:00"],
        "revolution": 3,
    }


def test_put_empty_body(env):
    _, client = env
    assert client.put("/api/config", json={}).status_code in (400, 422)


def test_put_bad_time(env):
    rig, client = env
    before = rig.store.current
    r = client.put("/api/config", json={"feed_times": ["07:00", "25:00", "19:00"]})
    assert r.status_code == 400
    assert "detail" in r.json()
    assert rig.store.current == before


def test_put_wrong_count(env):
    rig, client = env
    before = rig.store.current
    assert client.put("/api/config", json={"feed_times": ["07:00"]}).status_code == 400
    assert rig.store.current == before


def test_put_bad_revolution_keeps_times(env):
    rig, client = env
    before = rig.store.current
    r = client.put(
        "/api/config", json={"feed_times": ["07:00", "12:00", "19:00"], "revolution": 99}
    )
    assert r.status_code == 400
    assert rig.store.current == before


@pytest.mark.parametrize(
    ("outcome", "code"), [(Outcome.ACK, 200), (Outcome.NACK, 409), (Outcome.TIMEOUT, 504)]
)
def test_spin_outcomes(env, outcome, code):
    rig, client = env
    rig.link.outcome = outcome
    r = client.post("/api/actions/spin")
    assert r.status_code == code
    assert r.json()["outcome"] == outcome.value
    assert len(rig.link.sent) == 1


def test_stop(env):
    rig, client = env
    r = client.post("/api/actions/stop")
    assert r.status_code == 200
    assert r.json()["outcome"] == "ack"
    assert len(rig.link.sent) == 1


def test_time_sync_ok(env):
    rig, client = env
    rig.clock.set(dt.datetime(2026, 5, 4, 10, 0, 0))
    r = client.post("/api/actions/time-sync")
    assert r.status_code == 200
    assert r.json()["outcome"] == "ack"


def test_time_sync_nack(env):
    rig, client = env
    rig.clock.set(dt.datetime(2026, 5, 4, 10, 0, 0))
    rig.link.outcome = Outcome.NACK
    assert client.post("/api/actions/time-sync").status_code == 409


def test_time_sync_guard_window_and_force(env):
    rig, client = env
    rig.clock.set(dt.datetime(2026, 5, 4, 13, 0, 1))
    r = client.post("/api/actions/time-sync")
    assert r.status_code == 409
    assert "13:00" in r.json()["detail"]
    assert rig.link.sent == []
    r = client.post("/api/actions/time-sync?force=true")
    assert r.status_code == 200
    assert len(rig.link.sent) == 1


def test_time_sync_ntp_unsynced(env):
    rig, client = env
    rig.clock.synchronized = False
    r = client.post("/api/actions/time-sync")
    assert r.status_code == 409
    assert "NTP" in r.json()["detail"]


def test_events_limit_and_level(env):
    rig, client = env
    rig.events.info("t", "one")
    rig.events.warn("t", "two")
    rig.events.error("t", "three")
    msgs = [e["message"] for e in client.get("/api/events?limit=2").json()]
    assert msgs == ["two", "three"]
    entries = client.get("/api/events?level=warn").json()
    assert [e["message"] for e in entries] == ["two", "three"]
    assert {"ts", "level", "source", "message", "actor"} <= entries[0].keys()


@pytest.mark.parametrize("query", ["level=loud", "limit=0", "limit=1001"])
def test_events_validation(env, query):
    _, client = env
    assert client.get(f"/api/events?{query}").status_code == 422


def test_health(env):
    rig, client = env
    r = client.get("/api/health")
    assert r.status_code == 503
    assert r.json()["status"] == "degraded"
    rig.link.set_status()
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "link": "connected"}


def test_actor_from_header(env):
    rig, client = env
    client.post("/api/actions/spin", headers=IDENT)
    entry = rig.events.recent(1)[-1]
    assert entry.actor == "ann@example.com"


def test_actor_header_ignored_when_untrusted(tmp_path):
    rig, client = make(tmp_path, trust=False)
    client.post("/api/actions/spin", headers=IDENT)
    entry = rig.events.recent(1)[-1]
    assert entry.actor != "ann@example.com"
