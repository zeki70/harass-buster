"""Protocol v2 on the server: the LED count in the reply, and the person's own sign."""

import json

import pytest
from fastapi.testclient import TestClient

from server.main import create_app
from server.transcription import StaticTranscriber


@pytest.fixture
def client(tmp_path):
    app = create_app(
        data_dir=tmp_path,
        recorder_factory=None,
        transcriber=StaticTranscriber([]),
        diarizer_factory=lambda: None,
    )
    with TestClient(app) as c:
        c.data_dir = tmp_path
        yield c


def start(client, session_id="dev1"):
    response = client.post(
        "/api/sessions",
        json={"session_id": session_id, "consent_confirmed": True, "record_audio": False},
    )
    assert response.status_code == 200


def envelope(device_id, records, v=2):
    return json.dumps({"v": v, "device_id": device_id, "boot_id": f"{device_id}-1", "records": records})


def exchange(ws, device_id, records, v=2):
    ws.send_text(envelope(device_id, records, v))
    return ws.receive_json()


SIGN = {"type": "sign", "seq": 1, "device_ms": 100, "source": "gesture"}


def test_reply_says_zero_leds_without_a_session(client):
    with client.websocket_connect("/ws/device/A") as a:
        assert exchange(a, "A", []) == {"ok": True, "n": 0, "led": 0}


def test_sign_lights_the_other_persons_device_only(client):
    start(client)
    with client.websocket_connect("/ws/device/A") as a, client.websocket_connect("/ws/device/B") as b:
        assert exchange(a, "A", [SIGN]) == {"ok": True, "n": 1, "led": 0}
        assert exchange(b, "B", [])["led"] == 1


def test_sign_outside_a_session_lights_nothing(client):
    with client.websocket_connect("/ws/device/A") as a:
        assert exchange(a, "A", [SIGN]) == {"ok": True, "n": 1, "led": 0}
    start(client)
    with client.websocket_connect("/ws/device/B") as b:
        assert exchange(b, "B", [])["led"] == 0


def test_replayed_old_sign_does_not_light_an_led(client):
    start(client)
    with client.websocket_connect("/ws/device/A") as a, client.websocket_connect("/ws/device/B") as b:
        exchange(a, "A", [{"type": "gsr", "seq": 1, "device_ms": 20_000, "adc": 500}])
        exchange(a, "A", [{"type": "sign", "seq": 2, "device_ms": 1_000, "source": "button"}])
        assert exchange(b, "B", [])["led"] == 0


def test_sign_stays_out_of_status_and_sensor_files(client):
    start(client)
    with client.websocket_connect("/ws/device/A") as a:
        exchange(a, "A", [SIGN, {"type": "gsr", "seq": 2, "device_ms": 200, "adc": 500}])
    device = client.get("/api/status").json()["devices"]["A"]
    assert "sign" not in device["counts"]
    assert device["counts"]["gsr"] == 1
    assert client.post("/api/sessions/stop").status_code == 200
    assert "gesture" not in (client.data_dir / "dev1" / "sensor_A.jsonl").read_text(encoding="utf-8")


def test_sign_is_kept_in_the_private_signal_log(client):
    start(client)
    with client.websocket_connect("/ws/device/A") as a:
        exchange(a, "A", [SIGN])
    client.post("/api/sessions/stop")
    rows = (client.data_dir / "dev1" / "live_signals.jsonl").read_text(encoding="utf-8").splitlines()
    assert [(r["person"], r["signal"], r["accepted"], r["source"]) for r in map(json.loads, rows)] == [
        ("A", "button", True, "gesture")
    ]


def test_version_1_devices_still_work(client):
    with client.websocket_connect("/ws/device/A") as a:
        reply = exchange(a, "A", [{"type": "gsr", "seq": 1, "device_ms": 100, "adc": 500}], v=1)
    assert reply == {"ok": True, "n": 1, "led": 0}


def test_rejected_message_carries_no_led_count(client):
    with client.websocket_connect("/ws/device/A") as a:
        reply = exchange(a, "A", [{"type": "gsr", "seq": 1, "device_ms": 100, "adc": 5000}])
    assert reply["ok"] is False
    assert "led" not in reply


@pytest.mark.parametrize("source", ["", "Gesture", "a b", "x" * 33])
def test_sign_source_must_be_a_short_name(client, source):
    with client.websocket_connect("/ws/device/A") as a:
        assert exchange(a, "A", [{**SIGN, "source": source}])["ok"] is False
