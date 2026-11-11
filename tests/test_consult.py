"""Post-meeting feedback and the person-initiated report to the consultation desk."""

import pytest
from fastapi.testclient import TestClient

from server.consult import LocalDeskInbox, OutgoingReport
from server.main import create_app
from server.storage import SessionStore

TOKEN = "desk-secret"
ME = {"X-Person-Token": "tb"}
BASE = "/api/me/B/sessions"
START = 1_793_000_000_000
SEGS = [
    {"id": i, "start_ms": i * 20_000, "end_ms": i * 20_000 + 5_000, "speaker": "AB"[i % 2], "text": f"発言{i}"}
    for i in range(10)
]
CANDIDATES = {
    "rows": [],
    "unlinked_reactions": [
        {"person": "A", "t_ms": 41_000, "source": "gsr", "gsr_z": 9.0, "quality": [], "simultaneous": False},
        {"person": "B", "t_ms": 42_000, "source": "gsr", "gsr_z": 4.0, "quality": [], "simultaneous": False},
    ],
    "periods": [],
    "profiles": {},
}


def make_session(root, sid="c1", transcript=True):
    st = SessionStore(root, sid)
    st.create()
    st.write_json("manifest.json", {"session_id": sid, "start_unix_ms": START, "stop_unix_ms": START + 200_000})
    if transcript:
        st.write_json("transcript.json", {"audio_offset_ms": 0, "segments": SEGS})
    st.write_json("candidates.json", CANDIDATES)
    if transcript:
        st.write_json("release.json", {"released_unix_ms": START})
    return st


def client_for(tmp_path, token=TOKEN, sender=None):
    app = create_app(
        data_dir=tmp_path / "sessions",
        recorder_factory=None,
        diarizer_factory=lambda: None,
        desk_token=token,
        desk_dir=tmp_path / "desk",
        report_sender=sender,
        person_tokens={"A": "ta", "B": "tb"},
    )
    return TestClient(app)


@pytest.fixture
def client(tmp_path):
    make_session(tmp_path / "sessions")
    with client_for(tmp_path) as c:
        c.root = tmp_path
        yield c


def test_feedback_is_stored_as_given_and_can_be_cleared(client):
    r = client.put(f"{BASE}/c1/feedback", json={"overall": "fine", "note": "  特になし  "}, headers=ME)
    assert r.status_code == 200
    assert r.json()["overall"] == "fine" and r.json()["note"] == "特になし"
    timeline = client.get(f"{BASE}/c1/timeline", headers=ME).json()
    assert timeline["feedback"]["overall"] == "fine"
    assert client.put(f"{BASE}/c1/feedback", json={"overall": None}, headers=ME).json() is None


@pytest.mark.parametrize(
    "path,body",
    [
        ("/api/me/B/sessions/c1/feedback", {"overall": "harassed"}),
        ("/api/me/B/sessions/c1/feedback", {"overall": "fine", "note": "x" * 1001}),
    ],
)
def test_feedback_validation(client, path, body):
    assert client.put(path, json=body, headers=ME).status_code == 422


def test_feedback_needs_the_persons_own_token(client):
    url = f"{BASE}/c1/feedback"
    assert client.put(url, json={"overall": "fine"}).status_code == 401
    assert client.put(url, json={"overall": "fine"}, headers={"X-Person-Token": "ta"}).status_code == 401
    assert client.put("/api/me/C/sessions/c1/feedback", json={"overall": "fine"}, headers=ME).status_code == 404


def test_preview_does_not_send(client):
    client.put(f"{BASE}/c1/feedback", json={"overall": "want_consult", "note": "<script>x</script>"}, headers=ME)
    r = client.post(f"{BASE}/c1/consult/preview", headers=ME, json={"scenes": ["seg:2"], "message": "相談したい"})
    assert r.status_code == 200
    assert "誰かに相談したい" in r.text and "相談したい" in r.text
    assert "<script>x" not in r.text  # escaped
    assert client.get("/api/desk/reports", headers={"X-Desk-Token": TOKEN}).json() == []


def test_send_requires_confirmation(client):
    r = client.post(f"{BASE}/c1/consult/send", headers=ME, json={"scenes": ["seg:2"], "confirmed": False})
    assert r.status_code == 400
    assert client.get("/api/desk/reports", headers={"X-Desk-Token": TOKEN}).json() == []


def test_send_delivers_to_desk_and_keeps_a_record(client):
    client.put(f"{BASE}/c1/feedback", json={"overall": "bothered"}, headers=ME)
    r = client.post(f"{BASE}/c1/consult/send", headers=ME,
        json={"scenes": ["seg:2", "rx:B:42000"], "message": "一度話を聞いてほしい", "confirmed": True},
    )
    assert r.status_code == 200, r.text
    receipt = r.json()["receipt"]
    listing = client.get("/api/desk/reports", headers={"X-Desk-Token": TOKEN}).json()
    assert [m["report_id"] for m in listing] == [receipt]
    assert listing[0]["by"] == "B" and listing[0]["overall"] == "bothered"
    html = client.get(f"/api/desk/reports/{receipt}", headers={"X-Desk-Token": TOKEN}).text
    assert "一度話を聞いてほしい" in html and "少し気になることがあった" in html
    timeline = client.get(f"{BASE}/c1/timeline", headers=ME).json()
    assert timeline["consult_sent"][0]["receipt"] == receipt
    other = client.get("/api/me/A/sessions/c1/timeline", headers={"X-Person-Token": "ta"}).json()
    assert other["consult_sent"] == [] and other["feedback"] is None


def test_report_never_contains_the_other_persons_body_data(client):
    r = client.post(f"{BASE}/c1/consult/send", headers=ME, json={"scenes": ["rx:A:41000"], "confirmed": True})
    assert r.status_code == 403


def test_feedback_only_report_without_transcript(tmp_path):
    make_session(tmp_path / "sessions", "c2", transcript=False)
    with client_for(tmp_path) as c:
        c.put(f"{BASE}/c2/feedback", json={"overall": "want_consult", "note": "話したい"}, headers=ME)
        r = c.post(f"{BASE}/c2/consult/send", headers=ME, json={"confirmed": True})
        assert r.status_code == 200, r.text
        html = c.get(f"/api/desk/reports/{r.json()['receipt']}", headers={"X-Desk-Token": TOKEN}).text
        assert "話したい" in html


def test_empty_report_is_refused(client):
    r = client.post(f"{BASE}/c1/consult/send", headers=ME, json={"confirmed": True})
    assert r.status_code == 409  # no scenes, no feedback, no message


def test_skip_answer_is_not_written_into_the_report(client):
    client.put(f"{BASE}/c1/feedback", json={"overall": "skip"}, headers=ME)
    html = client.post(f"{BASE}/c1/consult/preview", headers=ME, json={"message": "メモ"}).text
    assert "答えない" not in html


def test_desk_needs_token(client):
    assert client.get("/api/desk/reports").status_code == 401
    assert client.get("/api/desk/reports", headers={"X-Desk-Token": "wrong"}).status_code == 401
    assert client.get("/api/desk/reports/../../etc", headers={"X-Desk-Token": TOKEN}).status_code == 404
    assert client.get("/api/desk/reports/r1-zzzzzzzz", headers={"X-Desk-Token": TOKEN}).status_code == 404


def test_without_desk_token_sending_is_disabled(tmp_path):
    make_session(tmp_path / "sessions")
    with client_for(tmp_path, token=None) as c:
        assert c.get("/api/desk/status").json() == {"available": False}
        r = c.post(f"{BASE}/c1/consult/send", headers=ME, json={"scenes": ["seg:2"], "confirmed": True})
        assert r.status_code == 503
        assert c.get("/api/desk/reports", headers={"X-Desk-Token": "x"}).status_code == 503


class BrokenSender:
    name = "broken"

    def send(self, report: OutgoingReport) -> str:
        raise OSError("network down")


def test_delivery_failure_is_reported_and_not_recorded_as_sent(tmp_path):
    make_session(tmp_path / "sessions")
    with client_for(tmp_path, sender=BrokenSender()) as c:
        r = c.post(f"{BASE}/c1/consult/send", headers=ME, json={"scenes": ["seg:2"], "confirmed": True})
        assert r.status_code == 502
        assert c.get(f"{BASE}/c1/timeline", headers=ME).json()["consult_sent"] == []


def test_inbox_ids_are_unique(tmp_path):
    inbox = LocalDeskInbox(tmp_path, clock_ms=lambda: 5)
    report = OutgoingReport("s", "B", "<p>x</p>", {"ranges": []}, None)
    assert inbox.send(report) != inbox.send(report)
    assert len(inbox.list()) == 2


def test_scenes_wait_for_the_one_button_analysis(tmp_path):
    st = make_session(tmp_path / "sessions", "c3")
    (st.dir / "release.json").unlink()
    with client_for(tmp_path) as c:
        r = c.post(f"{BASE}/c3/consult/preview", headers=ME, json={"scenes": ["seg:2"]})
        assert r.status_code == 409
        c.put(f"{BASE}/c3/feedback", json={"overall": "bothered"}, headers=ME)
        assert c.post(f"{BASE}/c3/consult/preview", headers=ME, json={}).status_code == 200  # own words only
