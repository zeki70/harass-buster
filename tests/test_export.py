import wave

import pytest
from fastapi.testclient import TestClient

from server.analysis.classifier import StaticClassifier
from server.export.context import Anchor, FixedWindowSelector
from server.export.report import ExportError, ExportRequest, build_report
from server.main import create_app
from server.storage import SessionStore
from server.transcription import StaticTranscriber

SEGS = [
    {"id": i, "start_ms": i * 20_000, "end_ms": i * 20_000 + 5_000, "speaker": "AB"[i % 2], "text": f"発言{i}<b>"}
    for i in range(20)
]  # 0..385 s


def test_fixed_window_snaps_to_utterances_and_merges():
    sel = FixedWindowSelector(60_000)
    ranges = sel.select([Anchor(100_000, 105_000, "seg:5"), Anchor(140_000, 145_000, "seg:7")], SEGS, 400_000)
    assert len(ranges) == 1  # windows overlap -> one continuous excerpt
    assert ranges[0].start_ms == 40_000 and ranges[0].end_ms == 205_000
    assert ranges[0].anchors == ("seg:5", "seg:7")
    # a window edge inside an utterance is widened to include it whole
    (r,) = FixedWindowSelector(62_000).select([Anchor(100_000, 105_000, "seg:5")], SEGS, 400_000)
    assert r.start_ms == 38_000 and r.end_ms == 167_000
    (r,) = FixedWindowSelector(57_000).select([Anchor(100_000, 105_000, "seg:5")], SEGS, 400_000)
    assert r.start_ms == 40_000 and r.end_ms == 165_000


def test_window_is_clipped_to_session():
    (r,) = FixedWindowSelector().select([Anchor(1_000, 3_000, "seg:0")], SEGS, 30_000)
    assert r.start_ms == 0 and r.end_ms == 30_000


def test_context_limit():
    with pytest.raises(ValueError):
        FixedWindowSelector(10**7)


def rx(person, t, **kw):
    base = {"person": person, "t_ms": t, "source": "gsr", "gsr_z": 7.5, "gsr_amp": 30, "hr_z": 2.4,
            "gsr_recovery_s": 12, "hr_delta_bpm": 9.0, "hr_recovery_s": 80, "hr_sustained": True,
            "quality": [], "simultaneous": False, "while_speaking": False}
    return {**base, **kw}


@pytest.fixture
def store(tmp_path):
    st = SessionStore(tmp_path, "ex1")
    st.create()
    with wave.open(str(st.dir / "audio.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x01\x00" * 16000 * 400)
    st.write_json("manifest.json", {"session_id": "ex1", "start_unix_ms": 1_793_000_000_000,
                                    "stop_unix_ms": 1_793_000_400_000, "audio": {"start_unix_ms": 1_793_000_000_000}})
    st.write_json("transcript.json", {"audio_offset_ms": 0, "segments": SEGS})
    st.write_json("release.json", {"released_unix_ms": 0})
    st.write_json("analysis.json", {"items": [{"segment_id": 4, "level": 2, "types": ["mental_attack"],
                                               "quote": "x", "reason": "人格の否定に近い"}]})
    st.write_json("candidates.json", {
        "rows": [{"segment_id": 4, "category": "priority", "reactions": [rx("B", 82_000), rx("A", 82_500, gsr_z=99.9)]}]
        + [{"segment_id": s["id"], "category": None, "reactions": []} for s in SEGS if s["id"] != 4],
        "unlinked_reactions": [rx("A", 300_000, gsr_z=55.5)],
        "periods": [{"person": "A", "signal": "hr", "start_ms": 85_000, "end_ms": 120_000, "peak_z": 4.4},
                    {"person": "B", "signal": "hr", "start_ms": 86_000, "end_ms": 150_000, "peak_z": 3.3}],
        "profiles": {"B": {"hr_median_bpm": 64.0, "hr_spread_bpm": 2.1}, "A": {"hr_median_bpm": 77.7}},
    })
    st.write_json("self_report.json", {"seg:4": {"answer": "discomfort", "by": "B", "note": "言い返せなかった"}})
    return st


def test_report_contains_scene_context_and_only_own_physiology(store):
    html, summary = build_report(store, ExportRequest("B", ("seg:4",), False, False), FixedWindowSelector())
    assert summary["ranges"] == [{"start_ms": 0, "end_ms": 205_000, "anchors": ["seg:4"]}]
    assert "発言4&lt;b&gt;" in html and "<b>発言" not in html  # escaped
    assert "発言10" in html and "発言11" not in html  # ±2 min only
    assert "不快だった" in html and "言い返せなかった" in html
    assert "7.5" in html and "3.3" in html and "64.0" in html  # B's own reaction, period, usual pulse
    assert "99.9" not in html and "4.4" not in html and "77.7" not in html  # never A's physiology
    assert "AIの目安" not in html  # AI off by default
    assert summary["hashes"]["audio.wav"] and summary["hashes"]["sensor_B.jsonl"] is None
    assert "<audio" not in html


def test_ai_and_audio_are_opt_in(store):
    html, _ = build_report(store, ExportRequest("B", ("seg:4",), True, True), FixedWindowSelector(10_000))
    assert "AIの目安: 段階2（精神的な攻撃）" in html and "認定ではありません" in html
    assert 'src="data:audio/wav;base64,' in html


def test_cannot_export_other_persons_reaction(store):
    with pytest.raises(ExportError):
        build_report(store, ExportRequest("B", ("rx:A:300000",), False, False), FixedWindowSelector())
    html, _ = build_report(store, ExportRequest("A", ("rx:A:300000",), False, False), FixedWindowSelector())
    assert "55.5" in html


def test_unknown_scene_rejected(store):
    with pytest.raises(ExportError):
        build_report(store, ExportRequest("B", ("seg:999",), False, False), FixedWindowSelector())


def test_export_endpoint_saves_copy(store, tmp_path):
    app = create_app(data_dir=tmp_path, recorder_factory=None, transcriber=StaticTranscriber([]),
                     diarizer_factory=lambda: None, classifier_factory=lambda: StaticClassifier(),
                     person_tokens={"A": "ta", "B": "tb"})
    me = {"X-Person-Token": "tb"}
    with TestClient(app) as c:
        r = c.post("/api/me/B/sessions/ex1/export", json={"scenes": ["seg:4"]}, headers=me)
        assert r.status_code == 200
        assert "attachment" in r.headers["content-disposition"]
        assert "会話の記録" in r.text
        assert len(list((store.dir / "exports").glob("*.html"))) == 1
        assert c.post("/api/me/B/sessions/ex1/export", json={"scenes": ["rx:A:300000"]}, headers=me).status_code == 403
        assert c.post("/api/me/B/sessions/ex1/export", json={"scenes": ["../x"]}, headers=me).status_code == 422
        assert c.post("/api/me/B/sessions/ex1/export", json={"scenes": []}, headers=me).status_code == 422
        assert c.post("/api/me/B/sessions/ex1/export", json={"scenes": ["seg:4"]},
                      headers={"X-Person-Token": "ta"}).status_code == 401
        r = c.put("/api/me/B/sessions/ex1/self-report/seg:5", json={"answer": "unsure", "note": "メモ"}, headers=me)
        assert r.json()["seg:5"]["note"] == "メモ"
