"""Speakers decided by the AI from the text, in the same call as the levels (one-button analysis)."""

import time

from fastapi.testclient import TestClient

from server.analysis.classifier import StaticClassifier, build_prompt
from server.analysis.sentences import guess_speaker, split_sentences
from server.main import create_app
from server.transcription import Segment, StaticTranscriber
from tests.test_server import FakeRecorder


def test_split_on_punctuation_and_pauses_keeps_word_times():
    words = [[0, 400, "申し訳"], [400, 900, "ありません。"], [1000, 1500, "あなた"], [1500, 2000, "馬鹿なの?"],
             [3000, 3400, "はい"]]  # 1 s pause before "はい"
    assert split_sentences(words) == [
        {"start_ms": 0, "end_ms": 900, "text": "申し訳ありません。"},
        {"start_ms": 1000, "end_ms": 2000, "text": "あなた馬鹿なの?"},
        {"start_ms": 3000, "end_ms": 3400, "text": "はい"},
    ]


def test_long_runs_without_punctuation_are_cut():
    words = [[i * 100, i * 100 + 90, "あいうえおかきくけこ"] for i in range(10)]
    assert len(split_sentences(words)) >= 2


def test_guess_comes_from_the_most_overlapping_utterance():
    segs = [{"start_ms": 0, "end_ms": 1000, "speaker": "A"}, {"start_ms": 1000, "end_ms": 5000, "speaker": "B"}]
    assert guess_speaker({"start_ms": 800, "end_ms": 3000}, segs) == "B"
    assert guess_speaker({"start_ms": 9000, "end_ms": 9500}, segs) is None


def test_prompt_asks_for_speakers_only_when_assigning():
    segs = [{"id": 0, "speaker": "A", "start_ms": 0, "text": "x"}]
    with_task = build_prompt(segs, {"A": "される側", "B": "する側"}, "r", True, "動画の音声です。")
    assert "speaker_guess" in with_task and "動画の音声です" in with_task
    plain = build_prompt(segs, {"A": "される側", "B": "する側"}, "r")
    assert "speaker_guess" not in plain and '"speaker": "A"' in plain


def wait(c, sid, kind):
    for _ in range(100):
        job = c.get(f"/api/sessions/{sid}/timeline").json()["jobs"][kind]
        if job and job["state"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_one_button_ai_sets_speakers_and_manual_rerun_keeps_fixes(tmp_path):
    transcriber = StaticTranscriber([Segment(0.0, 1.0, "申し訳ありません。"), Segment(1.2, 2.0, "あなた馬鹿なの?")])
    app = create_app(
        data_dir=tmp_path, recorder_factory=FakeRecorder, transcriber=transcriber, diarizer_factory=lambda: None,
        classifier_factory=lambda: StaticClassifier({1: 3}, speakers={0: "A", 1: "B"}),
        person_tokens={"A": "a", "B": "b"}, pc_recorder_factory=FakeRecorder,
    )
    with TestClient(app) as c:
        c.post("/api/sessions", json={"session_id": "s1", "record_audio": True, "consent_confirmed": True,
                                      "audio_source": "pc", "wearer": "A"})
        c.post("/api/sessions/stop")
        c.post("/api/sessions/s1/analyze", json={"use_ai": True})
        assert wait(c, "s1", "analyze")["state"] == "done"
        segs = c.get("/api/sessions/s1/timeline").json()["transcript"]["segments"]
        assert [(s["text"], s["speaker"], s["speaker_source"]) for s in segs] == [
            ("申し訳ありません。", "A", "ai"), ("あなた馬鹿なの?", "B", "ai")]
        # the wearer A hears B's line: the AI's reading of it is on A's screen as "heard"
        me = c.get("/api/me/A/sessions/s1/timeline", headers={"X-Person-Token": "a"}).json()
        assert next(r for r in me["candidates"]["rows"] if r["segment_id"] == 1)["listener"] == "A"
        # manual fix, then ② alone: the fix stays
        c.put("/api/sessions/s1/transcript/0", json={"speaker": "B"})
        c.post("/api/sessions/s1/classify")
        assert wait(c, "s1", "classify")["state"] == "done"
        segs = c.get("/api/sessions/s1/timeline").json()["transcript"]["segments"]
        assert segs[0]["speaker"] == "B"
