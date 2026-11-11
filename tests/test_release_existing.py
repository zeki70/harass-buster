"""Sessions analysed before the release rule become visible after the one-off migration."""

from server.release import is_released
from server.storage import SessionStore
from tools.release_existing import pending, release_one

START = 1_793_000_000_000


def make(root, sid, transcript):
    st = SessionStore(root, sid)
    st.create()
    st.write_json("manifest.json", {"session_id": sid, "start_unix_ms": START, "stop_unix_ms": START + 5000})
    if transcript is not None:
        st.write_json("transcript.json", {"segments": transcript})
    return st


def test_only_transcribed_unreleased_sessions_are_pending(tmp_path):
    make(tmp_path, "old", [{"id": 0, "start_ms": 0, "end_ms": 1000, "speaker": "A", "text": "x"}])
    make(tmp_path, "raw", None)  # never analysed: stays hidden until the button is pressed
    done = make(tmp_path, "new", [])
    done.write_json("release.json", {"released_unix_ms": 1})
    assert pending(tmp_path) == ["old"]


def test_release_refuses_with_current_code_and_marks_released(tmp_path):
    st = make(tmp_path, "old", [{"id": 0, "start_ms": 0, "end_ms": 1000, "speaker": "A", "text": "x"}])
    r = release_one(tmp_path, "old")
    assert r["re_fused"] and r["segments"] == 1 and r["ai"] is False
    assert st.read_json("candidates.json") is not None and is_released(st)
    assert pending(tmp_path) == []


def test_empty_transcript_is_released_without_fusion(tmp_path):
    st = make(tmp_path, "silent", [])
    assert release_one(tmp_path, "silent")["re_fused"] is False
    assert is_released(st) and st.read_json("candidates.json") is None
