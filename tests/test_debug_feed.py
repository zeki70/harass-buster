"""Debug feed for the hardware members: everything a device sent, as sent."""

import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server.debug_feed import MAX_RAW_CHARS, History, is_notable, rejected, warnings
from server.main import create_app
from server.transcription import StaticTranscriber


def make_client(tmp_path, **kw):
    app = create_app(
        data_dir=tmp_path,
        recorder_factory=None,
        transcriber=StaticTranscriber([]),
        diarizer_factory=lambda: None,
        **{"debug_screen": True, **kw},
    )
    return TestClient(app)


@pytest.fixture
def client(tmp_path):
    with make_client(tmp_path) as c:
        yield c


def envelope(device_id, records):
    return json.dumps({"v": 2, "device_id": device_id, "boot_id": f"{device_id}-1", "records": records})


def next_of(ws, kind):
    while True:
        message = ws.receive_json()
        if message["kind"] == kind:
            return message


GSR = {"type": "gsr", "seq": 1, "device_ms": 100, "adc": 500}
SIGN = {"type": "sign", "seq": 2, "device_ms": 110, "source": "gesture"}


def test_every_record_reaches_the_debug_screen(client):
    with client.websocket_connect("/ws/debug") as debug, client.websocket_connect("/ws/device/A") as a:
        a.send_text(envelope("A", [GSR, SIGN]))
        a.receive_json()
        message = next_of(debug, "received")
    assert message["device_id"] == "A"
    assert message["boot_id"] == "A-1"
    assert message["records"] == [GSR, SIGN]
    assert message["reply"] == {"ok": True, "n": 2}
    assert json.loads(message["raw"])["records"] == [GSR, SIGN]
    assert message["warnings"] == []
    assert isinstance(message["recv_unix_ms"], int)


def test_connect_and_disconnect_are_shown(client):
    with client.websocket_connect("/ws/debug") as debug:
        with client.websocket_connect("/ws/device/B"):
            assert next_of(debug, "link")["event"] == "connected"
        assert next_of(debug, "link")["event"] == "disconnected"


def test_rejected_message_shows_the_reason_and_what_was_sent(client):
    bad = envelope("A", [{**GSR, "adc": 5000}])
    with client.websocket_connect("/ws/debug") as debug, client.websocket_connect("/ws/device/A") as a:
        a.send_text(bad)
        a.receive_json()
        message = next_of(debug, "rejected")
    assert "adc" in message["error"]
    assert message["raw"] == bad


def test_wrong_device_id_in_the_body_is_shown(client):
    with client.websocket_connect("/ws/debug") as debug, client.websocket_connect("/ws/device/A") as a:
        a.send_text(envelope("B", [GSR]))
        message = next_of(debug, "rejected")
    assert "does not match" in message["error"]


def test_refused_connection_is_shown_without_the_token(tmp_path):
    with make_client(tmp_path, device_token="secret") as client:
        with client.websocket_connect("/ws/debug") as debug:
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect("/ws/device/A?token=guess"):
                    pass
            message = next_of(debug, "link")
    assert message["event"] == "refused"
    assert "guess" not in json.dumps(message)


def test_everything_is_shown_during_a_session_too(client):
    start = {"session_id": "dbg", "consent_confirmed": True, "record_audio": False}
    with client.websocket_connect("/ws/debug") as debug, client.websocket_connect("/ws/device/A") as a:
        client.post("/api/sessions", json=start)
        a.send_text(envelope("A", [SIGN]))
        a.receive_json()
        assert next_of(debug, "received")["records"] == [SIGN]


def test_keepalive_messages_are_shown(client):
    with client.websocket_connect("/ws/debug") as debug, client.websocket_connect("/ws/device/A") as a:
        a.send_text(envelope("A", []))
        a.receive_json()
        assert next_of(debug, "received")["records"] == []


def test_unknown_keys_are_kept_and_flagged(client):
    record = {**GSR, "temp": 36.5}
    raw = json.dumps({"v": 2, "device_id": "A", "boot_id": "A-1", "records": [record], "extra": 1})
    with client.websocket_connect("/ws/debug") as debug, client.websocket_connect("/ws/device/A") as a:
        a.send_text(raw)
        assert a.receive_json()["ok"] is True
        message = next_of(debug, "received")
    assert message["records"] == [record]
    assert "未定義のキー: extra" in message["warnings"]
    assert "records[0] (gsr) 未定義のキー: temp" in message["warnings"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"v": 1, "records": []}, "v:1"),
        ({"records": [{"type": "gsr", "adc": 2000}]}, "1023"),
        ({"records": [{"type": "hello", "seq": 5}]}, "hello"),
    ],
)
def test_accepted_but_off_spec_values_are_flagged(raw, expected):
    assert any(expected in warning for warning in warnings(raw))


def test_not_json_is_shown_as_sent(client):
    with client.websocket_connect("/ws/debug") as debug, client.websocket_connect("/ws/device/A") as a:
        a.send_text("gsr=512")
        assert a.receive_json()["ok"] is False
        assert next_of(debug, "rejected")["raw"] == "gsr=512"


def test_binary_frame_is_refused_and_shown(client):
    with client.websocket_connect("/ws/debug") as debug, client.websocket_connect("/ws/device/A") as a:
        a.send_bytes(bytes([1, 2, 255]))
        assert a.receive_json()["ok"] is False
        assert next_of(debug, "rejected")["raw"] == "01 02 ff"
        a.send_text(envelope("A", [GSR]))  # the connection survives
        assert a.receive_json()["ok"] is True


def test_websocket_on_a_wrong_path_is_shown(client):
    with client.websocket_connect("/ws/debug") as debug:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/device/A"):
                pass
        message = next_of(debug, "link")
    assert message["event"] == "refused"
    assert "/device/A" in message["detail"]


def test_http_on_a_wrong_path_is_shown_without_the_query(client):
    with client.websocket_connect("/ws/debug") as debug:
        assert client.post("/api/data?token=secret", json={"adc": 1}).status_code in (404, 405)
        message = next_of(debug, "http")
    assert (message["method"], message["path"]) == ("POST", "/api/data")
    assert "secret" not in json.dumps(message)


def test_screen_opened_later_still_sees_what_arrived_earlier(client):
    with client.websocket_connect("/ws/device/A") as a:
        a.send_text(envelope("A", [{"type": "hello", "seq": 0, "device_ms": 0}]))
        a.receive_json()
    with client.websocket_connect("/ws/debug") as debug:
        assert next_of(debug, "received")["records"][0]["type"] == "hello"


def test_steady_sensor_data_does_not_push_out_rare_messages():
    history = History(size=3)
    hello = {"kind": "received", "records": [{"type": "hello"}], "warnings": []}
    refused = {"kind": "link"}
    sensor = {"kind": "received", "records": [{"type": "gsr"}], "warnings": []}
    history.add(hello)
    history.add(refused)
    for _ in range(10):
        history.add(sensor)
    assert history.replay() == [hello, refused, sensor, sensor, sensor]


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ({"kind": "received", "records": [{"type": "ppg"}], "warnings": []}, False),
        ({"kind": "received", "records": [], "warnings": []}, False),
        ({"kind": "received", "records": [{"type": "ppg"}], "warnings": ["x"]}, True),
        ({"kind": "received", "records": [{"type": "sign"}], "warnings": []}, True),
        ({"kind": "rejected"}, True),
    ],
)
def test_notable_messages(message, expected):
    assert is_notable(message) is expected


def test_long_rejected_message_is_cut():
    assert len(rejected("A", "x" * (MAX_RAW_CHARS + 1), "bad", 1)["raw"]) == MAX_RAW_CHARS


def test_debug_page_is_served(client):
    response = client.get("/debug.html")
    assert response.status_code == 200
    assert "debug.js" in response.text


def test_debug_screen_is_off_unless_enabled(tmp_path):
    with (
        make_client(tmp_path, debug_screen=False) as c,
        pytest.raises(WebSocketDisconnect) as exc,
        c.websocket_connect("/ws/debug") as ws,
    ):
        ws.receive_json()
    assert exc.value.code == 4403
