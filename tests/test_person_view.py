"""Each participant sees only their own body data and answers (and the shared conversation)."""

import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server.main import create_app
from server.person_view import person_view
from server.storage import SessionStore

TOKENS = {"A": "ta", "B": "tb"}
START = 1_793_000_000_000
SEGS = [
    {"id": 0, "start_ms": 0, "end_ms": 2000, "speaker": "A", "text": "上司の発言"},
    {"id": 1, "start_ms": 3000, "end_ms": 5000, "speaker": "B", "text": "部下の発言"},
]
A_RX = {"person": "A", "t_ms": 4000, "source": "gsr", "gsr_z": 5.0, "quality": [], "simultaneous": True}
B_RX = {"person": "B", "t_ms": 1500, "source": "gsr", "gsr_z": 6.0, "quality": [], "simultaneous": True}
CANDS = {
    "candidate_level": 2,
    "ai_available": True,
    "coverage": {"A": {"usable": True}, "B": {"usable": True}},
    "profiles": {"A": {"hr_median_bpm": 70}, "B": {"hr_median_bpm": 90}},
    "periods": [{"person": "A", "signal": "hr"}, {"person": "B", "signal": "eda"}],
    "rows": [
        {"segment_id": 0, "speaker": "A", "listener": "B", "category": "ask_external", "display_level": 3,
         "reactions": [B_RX], "notes": ["Bの注記"]},
        {"segment_id": 1, "speaker": "B", "listener": "A", "category": "ask", "display_level": 1,
         "reactions": [A_RX], "notes": ["Aの注記"]},
    ],
    "unlinked_reactions": [{**A_RX, "t_ms": 9000}, {**B_RX, "t_ms": 9100}],
}
ANALYSIS = {"engine": "x", "items": [{"segment_id": 0, "level": 2}, {"segment_id": 1, "level": 0}], "candidates": [0]}
DATA = {
    "manifest": {"start_unix_ms": START, "devices": {"A": {"rates_hz": {}}, "B": {"rates_hz": {}}}},
    "devices": {"A": {"gsr": {"t": [1], "adc": [500]}}, "B": {"gsr": {"t": [1], "adc": [700]}}},
    "transcript": {"segments": SEGS},
    "analysis": ANALYSIS,
    "candidates": CANDS,
    "self_report": {
        "seg:0": {"answer": "discomfort", "by": "B"},
        "seg:1": {"answer": "unsure", "by": "A"},
        "rx:B:9100": {"answer": "unsure", "by": "B"},
    },
    "feedback": {"A": {"overall": "fine"}, "B": {"overall": "want_consult"}},
    "consult_sent": [{"by": "B", "receipt": "r1"}],
    "released": True,
}


def _contains_other_person(view: dict, other: str) -> bool:
    text = json.dumps(view, ensure_ascii=False)
    return f'"person": "{other}"' in text


@pytest.mark.parametrize("me,other", [("A", "B"), ("B", "A")])
def test_no_body_data_or_answers_of_the_other_person(me, other):
    view = person_view(DATA, me)
    assert not _contains_other_person(view, other)
    assert view["device"] == DATA["devices"][me]
    assert set(view["manifest"]["devices"]) == {me}
    assert set(view["candidates"]["profiles"]) == {me}
    assert all(p["person"] == me for p in view["candidates"]["periods"])
    assert all(v["by"] == me for v in view["self_report"].values())
    assert view["feedback"] == DATA["feedback"][me]
    assert all(s["by"] == me for s in view["consult_sent"])
    assert "simultaneous" not in json.dumps(view)  # would reveal that the other person reacted too


def test_rows_spoken_by_me_show_nothing_derived_from_the_listener():
    view = person_view(DATA, "A")
    spoke = next(r for r in view["candidates"]["rows"] if r["segment_id"] == 0)
    assert spoke == {"segment_id": 0, "speaker": "A", "listener": "B"}
    heard = next(r for r in view["candidates"]["rows"] if r["segment_id"] == 1)
    assert heard["notes"] == ["Aの注記"] and heard["reactions"][0]["person"] == "A"


def test_ask_external_is_shown_as_ask():
    heard = next(r for r in person_view(DATA, "B")["candidates"]["rows"] if r["segment_id"] == 0)
    assert heard["category"] == "ask"


def test_ai_levels_for_own_and_heard_utterances():
    """The speaker also gets the AI's reading of their own words, as feedback."""
    for me in ("A", "B"):
        assert [i["segment_id"] for i in person_view(DATA, me)["analysis"]["items"]] == [0, 1]
    # but the row of my own utterance still shows nothing derived from the listener's body
    own_row = next(r for r in person_view(DATA, "A")["candidates"]["rows"] if r["segment_id"] == 0)
    assert "display_level" not in own_row and "category" not in own_row


def test_transcript_is_shared():
    assert person_view(DATA, "A")["transcript"] == person_view(DATA, "B")["transcript"]


@pytest.fixture
def client(tmp_path):
    st = SessionStore(tmp_path, "p1")
    st.create()
    st.write_json("manifest.json", {"session_id": "p1", "start_unix_ms": START, "stop_unix_ms": START + 10_000})
    for person, adc in (("A", 500), ("B", 777)):
        (st.dir / f"sensor_{person}.jsonl").write_text(
            "".join(json.dumps({"recv_unix_ms": START + i * 100, "boot_id": "b", "seq": i, "device_ms": i * 100,
                                "type": "gsr", "adc": adc}) + "\n" for i in range(5)),
            encoding="utf-8",
        )
    app = create_app(data_dir=tmp_path, recorder_factory=None, diarizer_factory=lambda: None, person_tokens=TOKENS)
    with TestClient(app) as c:
        yield c


def test_operator_timeline_has_no_body_data(client):
    tl = client.get("/api/sessions/p1/timeline").json()
    assert set(tl) == {"manifest", "released", "transcript", "jobs"}
    assert "devices" not in tl["manifest"]
    assert "777" not in json.dumps(tl) and "500" not in json.dumps(tl)


def test_person_timeline_needs_own_token(client):
    assert client.get("/api/me/A/sessions/p1/timeline").status_code == 401
    assert client.get("/api/me/A/sessions/p1/timeline", headers={"X-Person-Token": "tb"}).status_code == 401
    a = client.get("/api/me/A/sessions/p1/timeline", headers={"X-Person-Token": "ta"}).json()
    assert a["device"]["gsr"]["adc"][0] == 500 and "777" not in json.dumps(a)


def test_live_waveform_goes_only_to_its_owner(client):
    with pytest.raises(WebSocketDisconnect) as refused, client.websocket_connect("/ws/me/A?token=tb") as ws:
        ws.receive_json()
    assert refused.value.code == 4401
    client.post("/api/sessions", json={"session_id": "p2", "record_audio": False, "consent_confirmed": True})
    with client.websocket_connect("/ws/me/A?token=ta") as me_a, client.websocket_connect("/ws/device/B") as dev_b:
        dev_b.send_text(json.dumps({"v": 3, "device_id": "B", "boot_id": "b1",
                                    "records": [{"type": "gsr", "seq": 0, "device_ms": 0, "adc": 600}]}))
        dev_b.receive_json()
        with client.websocket_connect("/ws/device/A") as dev_a:
            dev_a.send_text(json.dumps({"v": 3, "device_id": "A", "boot_id": "a1",
                                        "records": [{"type": "gsr", "seq": 0, "device_ms": 0, "adc": 501}]}))
            dev_a.receive_json()
        seen = []
        while not any(m.get("kind") == "samples" for m in seen):
            seen.append(me_a.receive_json())
    samples = [m for m in seen if m.get("kind") == "samples"]
    assert all(m["device_id"] == "A" for m in samples)
    assert all("devices" not in m for m in seen)
    client.post("/api/sessions/stop")


def test_demo_mode_needs_no_tokens_but_still_shows_only_own_data(tmp_path):
    st = SessionStore(tmp_path, "d1")
    st.create()
    st.write_json("manifest.json", {"session_id": "d1", "start_unix_ms": START, "stop_unix_ms": START + 10_000})
    (st.dir / "sensor_B.jsonl").write_text(
        json.dumps({"recv_unix_ms": START, "boot_id": "b", "seq": 0, "device_ms": 0, "type": "gsr", "adc": 777}) + "\n",
        encoding="utf-8",
    )
    app = create_app(data_dir=tmp_path, recorder_factory=None, diarizer_factory=lambda: None, demo=True)
    with TestClient(app) as c:
        assert c.get("/api/config").json() == {"demo": True}
        a = c.get("/api/me/A/sessions/d1/timeline")
        assert a.status_code == 200 and "777" not in a.text
        assert c.get("/api/me/C/sessions/d1/timeline").status_code == 404
        assert c.get("/api/desk/status").json() == {"available": True}
        assert c.get("/api/desk/reports").status_code == 200


def test_tokens_are_required_outside_demo(client):
    assert client.get("/api/config").json() == {"demo": False}
    assert client.get("/api/me/A/sessions/p1/timeline").status_code == 401


def test_nothing_is_shown_before_the_one_button_analysis():
    view = person_view({**DATA, "released": False}, "B")
    assert view["released"] is False
    assert view["transcript"] is None and view["analysis"] is None and view["candidates"] is None
    assert view["device"] == DATA["devices"]["B"]  # own raw waveform is not a result
