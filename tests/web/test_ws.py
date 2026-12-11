"""WebSocket /ws with TestClient (sync tests: the app runs on TestClient's own loop)."""

import pytest
from fastapi.testclient import TestClient

from feeder.core.events import Topic
from feeder.web.server import WebContext, create_app
from tests.support import ConsoleRig


@pytest.fixture
def rig(tmp_path):
    return ConsoleRig(tmp_path)


def client_for(rig, trust=True):
    ctx = WebContext(
        service=rig.service,
        console=rig.console,
        bus=rig.bus,
        events=rig.events,
        trust_identity_headers=trust,
    )
    return TestClient(create_app(ctx))


def receive_until(ws, msg_type, limit=20):
    for _ in range(limit):
        message = ws.receive_json()
        if message["type"] == msg_type:
            return message
    raise AssertionError(f"no {msg_type} message")


def test_hello(rig):
    rig.events.info("test", "before connect")
    with client_for(rig).websocket_connect("/ws") as ws:
        hello = ws.receive_json()
    assert hello["type"] == "hello"
    assert hello["state"]["config"]["feed_times"] == ["08:00", "13:00", "18:00"]
    assert hello["events"][-1]["message"] == "before connect"
    assert "cmd spin" in hello["commands"]


def test_console_command_and_actor(rig):
    headers = {"Tailscale-User-Login": "ann@example.com"}
    with client_for(rig).websocket_connect("/ws", headers=headers) as ws:
        ws.receive_json()
        ws.send_json({"type": "console", "id": 7, "line": "cmd spin"})
        reply = receive_until(ws, "console")
    assert reply["id"] == 7
    assert reply["lines"][0]["level"] == "ok"
    assert "ACK" in reply["lines"][0]["text"]
    assert any(e.actor == "ann@example.com" for e in rig.events.recent())


def test_identity_header_ignored_when_untrusted(rig):
    headers = {"Tailscale-User-Login": "mallory"}
    with client_for(rig, trust=False).websocket_connect("/ws", headers=headers) as ws:
        ws.receive_json()
        ws.send_json({"type": "console", "id": 1, "line": "cmd stop"})
        receive_until(ws, "console")
    assert all(e.actor != "mallory" for e in rig.events.recent())


def test_events_are_pushed(rig):
    with client_for(rig).websocket_connect("/ws") as ws:
        ws.receive_json()
        rig.events.warn("test", "pushed live")
        event = receive_until(ws, "event")
    assert event["data"]["message"] == "pushed live"
    assert event["data"]["level"] == "warn"


def test_state_pushed_on_status(rig):
    with client_for(rig).websocket_connect("/ws") as ws:
        ws.receive_json()
        rig.link.set_status()
        rig.bus.publish(Topic.STATUS, rig.link.last_status)
        state = receive_until(ws, "state")
    assert state["data"]["stm"]["logic_state"] == "WAITING"


def test_clear_flag(rig):
    with client_for(rig).websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "console", "id": 2, "line": "clear"})
        reply = receive_until(ws, "console")
    assert reply["clear"] is True


@pytest.mark.parametrize(
    "message",
    [
        {"type": "nope"},
        {"type": "console", "id": 1, "line": 5},
        {"type": "console", "id": 1, "line": "x" * 501},
        ["not", "a", "dict"],
    ],
)
def test_bad_messages_get_errors_and_keep_the_session(rig, message):
    with client_for(rig).websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_json(message)
        assert receive_until(ws, "error")["type"] == "error"
        ws.send_json({"type": "console", "id": 3, "line": "help"})
        assert receive_until(ws, "console")["id"] == 3


def test_invalid_json(rig):
    with client_for(rig).websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_text("{oops")
        assert receive_until(ws, "error")["message"] == "invalid JSON"


def test_disconnect_closes_subscription(rig):
    with client_for(rig) as client:
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()
            assert len(rig.bus._subs) == 1
        # the server side notices the close asynchronously
        for _ in range(100):
            if not rig.bus._subs:
                break
            import time

            time.sleep(0.01)
    assert rig.bus._subs == []


def test_index_page(rig):
    response = client_for(rig).get("/")
    assert response.status_code == 200
    assert "<title>Feeder</title>" in response.text
