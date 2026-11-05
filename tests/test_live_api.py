"""Live LED through FastAPI (PROJECT_SPEC §7.5): only the count is served, never the breakdown."""

import json

import pytest
from fastapi.testclient import TestClient

from server.main import create_app
from server.storage import SessionStore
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


def start(client, **kw):
    return client.post("/api/sessions", json={"consent_confirmed": True, "record_audio": False, **kw})


def gsr_envelope(device_id, first_seq, values):
    records = [
        {"type": "gsr", "seq": first_seq + i, "device_ms": (first_seq + i) * 100, "adc": v}
        for i, v in enumerate(values)
    ]
    return json.dumps({"v": 1, "device_id": device_id, "boot_id": "b1", "records": records})


CALM = [500 + (i % 3) - 1 for i in range(400)]


def send_reaction(client):
    with client.websocket_connect("/ws/device/B") as b:
        b.send_text(gsr_envelope("B", 0, CALM))
        b.receive_json()
        b.send_text(gsr_envelope("B", 400, [440] * 30))
        b.receive_json()


def led(client):
    return client.get("/api/status").json()["live"]["led"]


def test_button_needs_a_running_session(client):
    assert client.post("/api/live/button/B").status_code == 409


def test_unknown_person_is_404(client):
    start(client, session_id="led0")
    assert client.post("/api/live/button/Z").status_code == 404
    assert client.put("/api/live/body-opt-in/Z", json={"enabled": True}).status_code == 404


def test_status_shows_only_the_number_of_leds(client):
    start(client, session_id="led1")
    assert client.post("/api/live/button/B").json() == {"led": {"A": 1, "B": 0}}
    live = client.get("/api/status").json()["live"]
    assert live == {"led": {"A": 1, "B": 0}, "body_opt_in": {"A": False, "B": False}}
    client.post("/api/sessions/stop")
    assert client.get("/api/status").json()["live"] is None


def test_signal_breakdown_is_saved_but_not_served(client):
    start(client, session_id="led2", body_led_people=["B"])
    client.post("/api/live/button/B")
    manifest = client.post("/api/sessions/stop").json()
    assert manifest["live"] == {"body_opt_in_at_start": {"A": False, "B": True}}
    lines = (client.data_dir / "led2" / "live_signals.jsonl").read_text(encoding="utf-8").splitlines()
    row = json.loads(lines[0])
    assert (row["person"], row["signal"], row["accepted"]) == ("B", "button", True)
    assert row["unix_ms"] >= manifest["start_unix_ms"]
    served = client.get("/api/sessions/led2/timeline").text
    assert "live_signals" not in served
    assert '"signal"' not in served


def test_writes_after_close_do_not_reopen_files(tmp_path):
    store = SessionStore(tmp_path, "s1")
    store.create()
    store.close()
    store.append_live_signal({"signal": "late"})
    store.append_sensor("A", [{"seq": 1}])
    assert list(store.dir.iterdir()) == []


def test_body_led_can_be_switched_on_and_off_during_a_session(client):
    start(client, session_id="led3")
    r = client.put("/api/live/body-opt-in/B", json={"enabled": True})
    assert r.json()["body_opt_in"] == {"A": False, "B": True}
    r = client.put("/api/live/body-opt-in/B", json={"enabled": False})
    assert r.json()["body_opt_in"] == {"A": False, "B": False}


def test_gsr_reaction_lights_the_led_with_opt_in(client):
    start(client, session_id="led4", body_led_people=["B"])
    send_reaction(client)
    assert led(client) == {"A": 1, "B": 0}


def test_gsr_reaction_without_opt_in_stays_dark(client):
    start(client, session_id="led5")
    send_reaction(client)
    assert led(client) == {"A": 0, "B": 0}


def test_buffered_old_samples_do_not_light_the_led(client):
    start(client, session_id="led6", body_led_people=["B"])
    with client.websocket_connect("/ws/device/B") as b:
        b.send_text(gsr_envelope("B", 100_000, [500]))  # the newest sample fixes the clock offset
        b.receive_json()
        b.send_text(gsr_envelope("B", 0, CALM + [440] * 30))  # replayed after a reconnect
        b.receive_json()
    assert led(client) == {"A": 0, "B": 0}
