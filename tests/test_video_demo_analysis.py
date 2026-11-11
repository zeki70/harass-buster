"""Video demo analysis: speaker assignment, and "not measured" kept apart from "no reaction"."""

from server.analysis.fusion import fuse, measured_fraction
from server.analysis.pipeline import video_speakers


def test_one_voice_is_all_the_other_side():
    # 2026-11-11 recording: diarization put all 17 utterances on A, who was the one watching
    assert video_speakers(["A", "A", None], [3.0, 2.0, 1.0], wearer="A") == ["B", "B", "B"]


def test_two_voices_longer_one_is_the_other_side():
    out = video_speakers(["A", "B", "A", "B"], [1.0, 5.0, 1.0, 4.0], wearer="A")
    assert out == ["A", "B", "A", "B"]
    out = video_speakers(["A", "B", "A"], [5.0, 1.0, 5.0], wearer="A")
    assert out == ["B", "A", "B"]


def test_measured_fraction():
    times = list(range(0, 10_000, 100))  # 10 Hz for 10 s
    assert measured_fraction(times, 10, 0, 5000) == 1.0
    assert measured_fraction(times, 10, 20_000, 25_000) == 0.0
    assert measured_fraction(None, 10, 0, 1000) is None


def test_unmeasured_utterance_is_not_shown_as_no_reaction():
    segments = [
        {"id": 0, "start_ms": 12_000, "end_ms": 14_000, "speaker": "B", "text": "gap"},
        {"id": 1, "start_ms": 40_000, "end_ms": 42_000, "speaker": "B", "text": "ok"},
    ]
    measured = {"A": list(range(0, 10_000, 100)) + list(range(30_000, 60_000, 100))}
    cov = {"A": {"usable": True}, "B": {"usable": False}}
    rows = fuse(segments, None, {"A": [], "B": []}, cov, measured=measured)["rows"]
    gap, ok = rows
    assert gap["listener_measured"] is False and any("取れていない" in n for n in gap["notes"])
    assert ok["listener_measured"] is True and not any("取れていない" in n for n in ok["notes"])


def test_merge_to_main_voice_and_the_rest():
    from server.analysis.align import Turn
    from server.analysis.diarization import merge_to_main_and_rest

    turns = [Turn(0, 10, 4), Turn(10, 12, 0), Turn(12, 30, 4), Turn(30, 31, 2)]
    assert [t.speaker for t in merge_to_main_and_rest(turns)] == [0, 1, 0, 1]
    assert merge_to_main_and_rest([]) == []


def test_retranscribing_sets_the_old_ai_judgement_aside(tmp_path):
    import wave

    from server.analysis.pipeline import transcribe_session
    from server.storage import SessionStore
    from server.transcription import Segment, StaticTranscriber

    st = SessionStore(tmp_path, "r1")
    st.create()
    st.write_json("manifest.json", {"session_id": "r1", "start_unix_ms": 0, "audio": {"start_unix_ms": 0}})
    with wave.open(str(st.dir / "audio.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 16000)
    st.write_json("analysis.json", {"items": [{"segment_id": 0, "level": 3}]})
    transcribe_session(st, StaticTranscriber([Segment(0, 1, "x")]), None)
    assert st.read_json("analysis.json") is None
    assert st.read_json("analysis.stale.json")["items"][0]["level"] == 3
