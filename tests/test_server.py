"""End-to-end through FastAPI: device WebSockets, sessions, storage, transcript."""

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server.analysis.classifier import StaticClassifier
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
    transcriber = StaticTranscriber([Segment(0.0, 1.5, "何回説明すれば分かる？"), Segment(3.0, 4.0, "すみません")])
    app = create_app(
        data_dir=tmp_path,
        recorder_factory=FakeRecorder,
        transcriber=transcriber,
        diarizer_factory=lambda: None,
        classifier_factory=lambda: StaticClassifier({0: 2}),
    )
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
        assert a.receive_json() == {"ok": True, "n": 3, "led": 0}
        b.send_text(envelope("B", [0, 1]))
        assert b.receive_json() == {"ok": True, "n": 2, "led": 0}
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
    with client.websocket_connect("/ws/device/A") as a:  # device reconnected; seq 3-4 lost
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
    assert wait_job(client, "t6", "transcribe")["state"] == "done"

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


def wait_job(client, sid, kind):
    for _ in range(100):
        job = client.get(f"/api/sessions/{sid}/timeline").json()["jobs"][kind]
        if job and job["state"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_classify_flags_candidates_and_swap_speakers(client):
    start(client, session_id="t8", record_audio=True)
    client.post("/api/sessions/stop")
    assert client.post("/api/sessions/t8/classify").status_code == 409  # transcribe first
    client.post("/api/sessions/t8/transcribe")
    wait_job(client, "t8", "transcribe")
    client.put("/api/sessions/t8/transcript/0", json={"speaker": "A"})
    client.put("/api/sessions/t8/transcript/1", json={"speaker": "B"})
    swapped = client.post("/api/sessions/t8/transcript/swap-speakers").json()
    assert [s["speaker"] for s in swapped["segments"]] == ["B", "A"]

    assert client.post("/api/sessions/t8/classify").status_code == 202
    assert wait_job(client, "t8", "classify")["state"] == "done"
    analysis = client.get("/api/sessions/t8/timeline").json()["analysis"]
    assert analysis["candidates"] == [0]
    assert analysis["candidate_level"] == 2
    assert analysis["missing_segment_ids"] == []


def test_classifier_unavailable_is_reported(tmp_path):
    def no_key():
        raise RuntimeError("GEMINI_API_KEY is not set")

    app = create_app(
        data_dir=tmp_path,
        recorder_factory=FakeRecorder,
        transcriber=StaticTranscriber([Segment(0, 1, "x")]),
        diarizer_factory=lambda: None,
        classifier_factory=no_key,
    )
    with TestClient(app) as c:
        start(c, session_id="k1", record_audio=True)
        c.post("/api/sessions/stop")
        c.post("/api/sessions/k1/transcribe")
        wait_job(c, "k1", "transcribe")
        r = c.post("/api/sessions/k1/classify")
        assert r.status_code == 409
        assert "GEMINI_API_KEY" in r.json()["detail"]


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


def test_fusion_runs_after_transcribe_and_self_report_roundtrip(client):
    start(client, session_id="t9", record_audio=True)
    client.post("/api/sessions/stop")
    client.post("/api/sessions/t9/transcribe")
    wait_job(client, "t9", "transcribe")
    tl = client.get("/api/sessions/t9/timeline").json()
    assert tl["candidates"]["ai_available"] is False
    assert tl["candidates"]["coverage"]["B"]["usable"] is False  # no sensor data in this test
    assert client.post("/api/sessions/t9/fuse").status_code == 200

    r = client.put("/api/sessions/t9/self-report/seg:0", json={"answer": "discomfort", "by": "B"})
    assert r.json()["seg:0"]["answer"] == "discomfort"
    r = client.put("/api/sessions/t9/self-report/rx:B:1500", json={"answer": "unsure", "by": "B"})
    assert set(r.json()) == {"seg:0", "rx:B:1500"}
    r = client.put("/api/sessions/t9/self-report/seg:0", json={"answer": None, "by": "B"})
    assert set(r.json()) == {"rx:B:1500"}
    assert client.put("/api/sessions/t9/self-report/../x", json={"answer": "unsure", "by": "B"}).status_code != 200
    assert client.put("/api/sessions/t9/self-report/seg:abc", json={"answer": "unsure", "by": "B"}).status_code == 422
    assert client.put("/api/sessions/t9/self-report/seg:0", json={"answer": "bad", "by": "B"}).status_code == 422


def test_mark_baseline_end(client):
    assert client.post("/api/sessions/baseline-end").status_code == 409
    start(client, session_id="t10")
    b = client.post("/api/sessions/baseline-end").json()
    assert b["start_ms"] == 0 and b["end_ms"] >= 0
    manifest = client.post("/api/sessions/stop").json()
    assert manifest["baseline"] == b
