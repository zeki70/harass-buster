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


TOKENS = {"A": "token-a", "B": "token-b"}


@pytest.fixture
def client(tmp_path):
    transcriber = StaticTranscriber([Segment(0.0, 1.5, "何回説明すれば分かる？"), Segment(3.0, 4.0, "すみません")])
    app = create_app(
        data_dir=tmp_path,
        recorder_factory=FakeRecorder,
        transcriber=transcriber,
        diarizer_factory=lambda: None,
        classifier_factory=lambda: StaticClassifier({0: 2}),
        person_tokens=TOKENS,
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
    with client.websocket_connect("/ws/device/A") as a:  # device reconnected; seq 3-4 lost
        a.send_text(envelope("A", [5, 6]))
        a.receive_json()
    manifest = client.post("/api/sessions/stop").json()
    assert manifest["devices"]["A"]["missing"] == 2
    timeline = client.get("/api/me/A/sessions/t3/timeline", headers={"X-Person-Token": TOKENS["A"]}).json()
    ts = timeline["device"]["gsr"]["t"]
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
    # ① alone does not release the results (server/release.py)
    assert client.get("/api/sessions/t6/timeline").json()["transcript"] is None
    assert client.put("/api/sessions/t6/transcript/0", json={"speaker": "A"}).status_code == 409
    client.post("/api/sessions/t6/analyze", json={"use_ai": False})
    assert wait_job(client, "t6", "analyze")["state"] == "done"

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
    client.post("/api/sessions/t8/analyze", json={"use_ai": False})
    wait_job(client, "t8", "analyze")
    client.put("/api/sessions/t8/transcript/0", json={"speaker": "A"})
    client.put("/api/sessions/t8/transcript/1", json={"speaker": "B"})
    swapped = client.post("/api/sessions/t8/transcript/swap-speakers").json()
    assert [s["speaker"] for s in swapped["segments"]] == ["B", "A"]

    assert client.post("/api/sessions/t8/classify").status_code == 202
    assert wait_job(client, "t8", "classify")["state"] == "done"
    # segment 0 is now spoken by B, so it is A who heard it and may see the AI's reading of it
    analysis = client.get("/api/me/A/sessions/t8/timeline", headers={"X-Person-Token": TOKENS["A"]}).json()["analysis"]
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
    client.post("/api/sessions/t9/analyze", json={"use_ai": False})
    wait_job(client, "t9", "analyze")
    me = {"X-Person-Token": TOKENS["B"]}
    tl = client.get("/api/me/B/sessions/t9/timeline", headers=me).json()
    assert tl["candidates"]["ai_available"] is False
    assert tl["candidates"]["coverage"]["B"]["usable"] is False  # no sensor data in this test
    assert client.post("/api/sessions/t9/fuse").status_code == 200

    url = "/api/me/B/sessions/t9/self-report/"
    r = client.put(url + "seg:0", json={"answer": "discomfort"}, headers=me)
    assert r.json()["seg:0"]["answer"] == "discomfort" and r.json()["seg:0"]["by"] == "B"
    r = client.put(url + "rx:B:1500", json={"answer": "unsure"}, headers=me)
    assert set(r.json()) == {"seg:0", "rx:B:1500"}
    r = client.put(url + "seg:0", json={"answer": None}, headers=me)
    assert set(r.json()) == {"rx:B:1500"}
    assert client.put(url + "../x", json={"answer": "unsure"}, headers=me).status_code != 200
    assert client.put(url + "seg:abc", json={"answer": "unsure"}, headers=me).status_code == 422
    assert client.put(url + "seg:0", json={"answer": "bad"}, headers=me).status_code == 422
    assert client.put(url + "rx:A:1500", json={"answer": "unsure"}, headers=me).status_code == 403
    assert client.put(url + "seg:0", json={"answer": "unsure"}).status_code == 401


def test_mark_baseline_end(client):
    assert client.post("/api/sessions/baseline-end").status_code == 409
    start(client, session_id="t10")
    b = client.post("/api/sessions/baseline-end").json()
    assert b["start_ms"] == 0 and b["end_ms"] >= 0
    manifest = client.post("/api/sessions/stop").json()
    assert manifest["baseline"] == b


def test_v2_sign_records_are_accepted_but_not_stored(client):
    """Protocol v3 withdrew the LED; a v2 sender's sign records must not break or leak into storage."""
    assert start(client, session_id="t-sign").status_code == 200
    with client.websocket_connect("/ws/device/A") as a:
        a.send_text(
            json.dumps(
                {
                    "v": 2,
                    "device_id": "A",
                    "boot_id": "A-1",
                    "records": [
                        {"type": "gsr", "seq": 0, "device_ms": 0, "adc": 500},
                        {"type": "sign", "seq": 1, "device_ms": 10, "source": "button"},
                    ],
                }
            )
        )
        reply = a.receive_json()
    assert reply == {"ok": True, "n": 2}
    client.post("/api/sessions/stop")
    rows = (client.data_dir / "t-sign" / "sensor_A.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(r)["type"] for r in rows] == ["gsr"]
    assert not (client.data_dir / "t-sign" / "live_signals.jsonl").exists()


def test_one_button_analysis_runs_everything(client):
    assert start(client, session_id="t-all", record_audio=True).status_code == 200
    client.post("/api/sessions/stop")
    r = client.post("/api/sessions/t-all/analyze", json={"use_ai": True})
    assert r.status_code == 202, r.text
    job = wait_job(client, "t-all", "analyze")
    assert job["state"] == "done" and job["segments"] == 2 and job["ai"]["candidates"] >= 1
    assert (client.data_dir / "t-all" / "analysis.json").exists()
    assert (client.data_dir / "t-all" / "candidates.json").exists()


def test_one_button_without_ai_never_calls_the_classifier(tmp_path):
    def no_classifier():
        raise AssertionError("must not be built without opt-in")

    app = create_app(
        data_dir=tmp_path,
        recorder_factory=FakeRecorder,
        transcriber=StaticTranscriber([Segment(0, 1, "x")]),
        diarizer_factory=lambda: None,
        classifier_factory=no_classifier,
    )
    with TestClient(app) as c:
        c.post("/api/sessions", json={"session_id": "n1", "record_audio": True, "consent_confirmed": True})
        c.post("/api/sessions/stop")
        assert c.post("/api/sessions/n1/analyze", json={"use_ai": False}).status_code == 202
        job = wait_job(c, "n1", "analyze")
        assert job["state"] == "done" and job["ai"] is None
        assert not (tmp_path / "n1" / "analysis.json").exists()


def test_one_button_on_silence_finishes_without_error(tmp_path):
    app = create_app(
        data_dir=tmp_path,
        recorder_factory=FakeRecorder,
        transcriber=StaticTranscriber([]),
        diarizer_factory=lambda: None,
        classifier_factory=lambda: StaticClassifier({}),
    )
    with TestClient(app) as c:
        c.post("/api/sessions", json={"session_id": "q1", "record_audio": True, "consent_confirmed": True})
        c.post("/api/sessions/stop")
        c.post("/api/sessions/q1/analyze", json={"use_ai": True})
        job = wait_job(c, "q1", "analyze")
        assert job["state"] == "done" and job["segments"] == 0 and job["ai"] is None


class PcFakeRecorder(FakeRecorder):
    """Stands in for LoopbackRecorder (real WASAPI capture needs the hardware)."""

    used: list[str] = []

    def start(self) -> None:
        PcFakeRecorder.used.append(self.path.parent.name)
        super().start()


class BrokenRecorder:
    def __init__(self, path):
        self.path = path

    def start(self) -> None:
        raise RuntimeError("no loopback device")

    def stop(self):
        raise AssertionError("never started")


def _video_client(tmp_path, pc_factory):
    app = create_app(
        data_dir=tmp_path, recorder_factory=FakeRecorder, transcriber=StaticTranscriber([Segment(0, 1, "x")]),
        diarizer_factory=lambda: None, classifier_factory=lambda: StaticClassifier({0: 2}),
        person_tokens=TOKENS, pc_recorder_factory=pc_factory,
    )
    return TestClient(app)


def test_video_demo_records_pc_output_and_sets_roles(tmp_path):
    with _video_client(tmp_path, PcFakeRecorder) as c:
        body = {"session_id": "v1", "record_audio": True, "consent_confirmed": True, "audio_source": "pc", "wearer": "A"}
        assert c.post("/api/sessions", json=body).status_code == 200
        manifest = c.post("/api/sessions/stop").json()
    assert "v1" in PcFakeRecorder.used
    assert manifest["audio_source"] == "pc" and manifest["wearer"] == "A"
    assert manifest["roles"]["A"].startswith("される側") and manifest["roles"]["B"].startswith("する側")


def test_classifier_gets_the_roles_from_the_manifest(tmp_path):
    seen = {}

    class Spy(StaticClassifier):
        def classify(self, segments, roles, **kw):
            seen.update(roles)
            return super().classify(segments, roles, **kw)

    app = create_app(
        data_dir=tmp_path, recorder_factory=FakeRecorder, transcriber=StaticTranscriber([Segment(0, 1, "x")]),
        diarizer_factory=lambda: None, classifier_factory=lambda: Spy({0: 2}), person_tokens=TOKENS,
        pc_recorder_factory=PcFakeRecorder,
    )
    with TestClient(app) as c:
        c.post("/api/sessions", json={"session_id": "v2", "record_audio": True, "consent_confirmed": True,
                                      "audio_source": "pc", "wearer": "B"})
        c.post("/api/sessions/stop")
        c.post("/api/sessions/v2/analyze", json={"use_ai": True})
        assert wait_job(c, "v2", "analyze")["state"] == "done"
    assert seen["B"].startswith("される側") and seen["A"].startswith("する側")


def test_failed_recorder_leaves_no_half_session(tmp_path):
    with _video_client(tmp_path, BrokenRecorder) as c:
        r = c.post("/api/sessions", json={"session_id": "v3", "record_audio": True, "consent_confirmed": True,
                                          "audio_source": "pc"})
        assert r.status_code == 500
        assert not (tmp_path / "v3").exists()
        assert c.post("/api/sessions", json={"session_id": "v3", "record_audio": False,
                                             "consent_confirmed": True}).status_code == 200
