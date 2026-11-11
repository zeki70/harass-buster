"""Demo: a fresh "just recorded" copy of a session, so the one-button analysis can run live each time."""

import json

import pytest
from fastapi.testclient import TestClient

from server.demo import fresh_copy, new_demo_id
from server.main import create_app
from server.storage import SessionStore

START = 1_793_000_000_000


@pytest.fixture
def source(tmp_path):
    st = SessionStore(tmp_path, "src")
    st.create()
    st.write_json("manifest.json", {"session_id": "src", "start_unix_ms": START, "stop_unix_ms": START + 1000,
                                    "audio": {"start_unix_ms": START}, "baseline": {"start_ms": 0, "end_ms": 60000}})
    for name in ("audio.wav", "sensor_A.jsonl", "sensor_B.jsonl"):
        (st.dir / name).write_bytes(b"raw")
    for name in ("transcript.json", "analysis.json", "candidates.json", "self_report.json", "feedback.json",
                 "consult_sent.json", "release.json"):
        st.write_json(name, {"x": 1})
    return st


def test_copy_has_only_the_raw_recording(tmp_path, source):
    sid = fresh_copy(tmp_path, "src", now_s=0)
    files = sorted(p.name for p in (tmp_path / sid).iterdir())
    assert files == ["audio.wav", "manifest.json", "sensor_A.jsonl", "sensor_B.jsonl"]
    manifest = json.loads((tmp_path / sid / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["session_id"] == sid and manifest["demo_source"] == "src"
    assert manifest["start_unix_ms"] == START and manifest["baseline"]["end_ms"] == 60000


def test_ids_do_not_collide(tmp_path):
    taken = {"demo-19700101-090000"}
    sid = new_demo_id(0, lambda s: s in taken or s.startswith("demo-1970") and s.endswith("-090000"))
    assert sid not in taken


def test_source_without_audio_is_refused(tmp_path, source):
    (source.dir / "audio.wav").unlink()
    with pytest.raises(ValueError):
        fresh_copy(tmp_path, "src")


def test_endpoint_only_in_demo_mode(tmp_path, source):
    kw = {"data_dir": tmp_path, "recorder_factory": None, "diarizer_factory": lambda: None}
    with TestClient(create_app(**kw, person_tokens={"A": "a", "B": "b"})) as c:
        assert c.post("/api/demo/sessions", json={"source": "src"}).status_code in (404, 405)
    with TestClient(create_app(**kw, demo=True)) as c:
        r = c.post("/api/demo/sessions", json={"source": "src"})
        assert r.status_code == 200
        sid = r.json()["session_id"]
        assert c.get(f"/api/sessions/{sid}/timeline").json()["released"] is False
        assert c.post("/api/demo/sessions", json={"source": "../x"}).status_code == 422
        assert c.post("/api/demo/sessions", json={"source": "nope"}).status_code == 404


def test_operator_overview_shows_both_only_in_demo_and_after_release(tmp_path, source):
    (source.dir / "sensor_A.jsonl").write_text("", encoding="utf-8")
    (source.dir / "sensor_B.jsonl").write_text("", encoding="utf-8")
    source.write_json("candidates.json", {"rows": [], "unlinked_reactions": [{"person": "A"}, {"person": "B"}]})
    kw = {"data_dir": tmp_path, "recorder_factory": None, "diarizer_factory": lambda: None}
    with TestClient(create_app(**kw, demo=True)) as c:
        r = c.get("/api/sessions/src/overview")
        assert r.status_code == 200
        body = r.json()
        assert set(body["devices"]) == {"A", "B"}
        assert {x["person"] for x in body["candidates"]["unlinked_reactions"]} == {"A", "B"}
        assert "self_report" not in body and "feedback" not in body and "consult_sent" not in body
        (source.dir / "release.json").unlink()
        assert c.get("/api/sessions/src/overview").status_code == 409
    with TestClient(create_app(**kw, person_tokens={"A": "a", "B": "b"})) as c:
        assert c.get("/api/sessions/src/overview").status_code in (404, 405)
