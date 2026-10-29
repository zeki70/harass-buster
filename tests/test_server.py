"""End-to-end through FastAPI: device WebSockets, sessions, storage, transcript."""

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server.audio_capture import AudioMeta
from server.main import create_app
from server.storage import SessionStore
from server.transcription import Segment, StaticTranscriber


class FakeRecorder:
    """Writes a tiny WAV and reports metadata, without a microphone."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def start(self) -> None:
        import wave

        with wave.open(str(self.path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b"\x00\x00" * 1600)
        self.start_ms = int(time.time() * 1000)

    def stop(self) -> AudioMeta:
        return AudioMeta(self.path.name, 16000, self.start_ms, self.start_ms + 100, 1600, "fake")


@pytest.fixture
def client(tmp_path):
    transcriber = StaticTranscriber([Segment(0.0, 1.5, "何回説明すれば分かる？"), Segment(2.0, 3.0, "すみません")])
    app = create_app(data_dir=tmp_path, recorder_factory=FakeRecorder, transcriber=transcriber)
    with TestClient(app) as c:
        c.data_dir = tmp_path
        yield c


def envelope(device_id, seqs, boot="boot1", adc=500):
    return json.dumps(
        {
            "v": 1,
            "device_id": device_id,
            "boot_id": boot,
            "records": [{"type": "gsr", "seq": s, "device_ms": s * 100, "adc": adc} for s in seqs],
        }
    )


def start(client, **kw):
    body = {"consent_confirmed": True, "record_audio": False, **kw}
    return client.post("/api/sessions", json=body)


def test_session_requires_consent(client):
    r = client.post("/api/sessions", json={"consent_confirmed": False, "record_audio": False})
    assert r.status_code == 400


def test_a_and_b_with_identical_values_are_stored_separately(client):
    assert start(client, session_id="t1").status_code == 200
    with client.websocket_connect("/ws/device/A") as a, client.websocket_connect("/ws/device/B") as b:
        a.send_text(envelope("A", [0, 1, 2]))
        assert a.receive_json() == {"ok": True, "n": 3}
        b.send_text(envelope("B", [0, 1]))
        assert b.receive_json() == {"ok": True, "n": 2}
    manifest = client.post("/api/sessions/stop").json()
    assert manifest["devices"]["A"]["counts"] == {"gsr": 3}
    assert manifest["devices"]["B"]["counts"] == {"gsr": 2}
    store = SessionStore(client.data_dir, "t1")
    assert len(list(store.iter_sensor("A"))) == 3
    assert len(list(store.iter_sensor("B"))) == 2


def test_device_id_mismatch_closes_connection(client):
    start(client, session_id="t2")
    with client.websocket_connect("/ws/device/A") as a:
        a.send_text(envelope("B", [0]))
        with pytest.raises(WebSocketDisconnect):
            a.receive_json()
    client.post("/api/sessions/stop")
    assert list(SessionStore(client.data_dir, "t2").iter_sensor("B")) == []


def test_unknown_device_path_rejected(client):
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/device/Z") as ws:
        ws.receive_json()


def test_invalid_message_is_reported_and_connection_survives(client):
    with client.websocket_connect("/ws/device/A") as a:
        a.send_text("{not json")
        assert a.receive_json()["ok"] is False
        a.send_text(envelope("A", [0]))
        assert a.receive_json()["ok"] is True


def test_data_outside_session_is_not_stored_but_counted(client):
    with client.websocket_connect("/ws/device/A") as a:
        a.send_text(envelope("A", [0, 1]))
        a.receive_json()
    assert client.get("/api/status").json()["devices"]["A"]["counts"] == {"gsr": 2}
    assert list(client.data_dir.iterdir()) == []


def test_reconnect_with_gap_is_measured(client):
    start(client, session_id="t3")
    with client.websocket_connect("/ws/device/A") as a:
        a.send_text(envelope("A", [0, 1, 2]))
        a.receive_json()
    with client.websocket_connect("/ws/device/A") as a:  # bridge reconnected; seq 3-4 lost
        a.send_text(envelope("A", [5, 6]))
        a.receive_json()
    manifest = client.post("/api/sessions/stop").json()
    assert manifest["devices"]["A"]["missing"] == 2
    timeline = client.get("/api/sessions/t3/timeline").json()
    ts = timeline["devices"]["A"]["gsr"]["t"]
    assert ts == sorted(ts) and len(ts) == 5


def test_second_session_cannot_start_while_running(client):
    start(client, session_id="t4")
    assert start(client, session_id="t5").status_code == 409
    client.post("/api/sessions/stop")
    assert start(client, session_id="t4").status_code == 409  # id already used


@pytest.mark.parametrize("sid", ["../x", "a/b", "..", "x" * 65])
def test_bad_session_ids(client, sid):
    assert start(client, session_id=sid).status_code == 409
    assert client.get(f"/api/sessions/{sid}/timeline").status_code == 404


def test_audio_transcribe_and_speaker_labeling(client):
    start(client, session_id="t6", record_audio=True)
    assert client.get("/api/status").json()["session"]["recording_audio"] is True
    client.post("/api/sessions/stop")

    r = client.post("/api/sessions/t6/transcribe")
    assert r.status_code == 202
    for _ in range(50):
        job = client.get("/api/sessions/t6/timeline").json()["transcription_job"]
        if job["state"] != "running":
            break
        time.sleep(0.05)
    assert job["state"] == "done"

    transcript = client.get("/api/sessions/t6/timeline").json()["transcript"]
    assert [s["speaker"] for s in transcript["segments"]] == [None, None]
    first = transcript["segments"][0]
    assert first["end_ms"] - first["start_ms"] == 1500

    updated = client.put("/api/sessions/t6/transcript/0", json={"speaker": "A"}).json()
    assert updated["segments"][0]["speaker"] == "A"
    assert updated["segments"][1]["speaker"] is None
    assert client.put("/api/sessions/t6/transcript/9", json={"speaker": "A"}).status_code == 404
    assert client.put("/api/sessions/t6/transcript/0", json={"speaker": "C"}).status_code == 422
    assert client.get("/api/sessions/t6/audio").status_code == 200


def test_transcribe_without_audio_is_refused(client):
    start(client, session_id="t7")
    client.post("/api/sessions/stop")
    assert client.post("/api/sessions/t7/transcribe").status_code == 409


def test_device_token_enforced(tmp_path):
    app = create_app(data_dir=tmp_path, recorder_factory=None, transcriber=StaticTranscriber([]), device_token="s3cret")
    with TestClient(app) as c:
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/ws/device/A") as ws:
                ws.receive_json()
        with c.websocket_connect("/ws/device/A?token=s3cret") as ws:
            ws.send_text(envelope("A", [0]))
            assert ws.receive_json()["ok"] is True
