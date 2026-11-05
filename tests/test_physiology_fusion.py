import numpy as np
import pytest

from server.analysis.fusion import fuse, link, mark_simultaneous
from server.analysis.physiology import (
    Reaction,
    _moving_average,
    coverage,
    person_reactions,
)
from server.timeline import device_series
from tools.synth_physiology import PlannedReaction, synth_rows

START = 1_000_000


def series_for(person, duration, plan, seed=1):
    return device_series(synth_rows(person, duration, plan, START, seed), START, 10**9)


@pytest.fixture(scope="module")
def reacting():
    return person_reactions("B", series_for("B", 150, [PlannedReaction(70, 1.4, 12, 90)]))


def test_planned_reaction_is_detected_near_stimulus(reacting):
    assert len(reacting) == 1
    r = reacting[0]
    assert 69_000 <= r.t_ms <= 73_000
    assert r.gsr_z >= 3
    assert r.hr_delta_bpm is not None and r.hr_delta_bpm >= 5
    assert r.hr_sustained is True
    assert r.gsr_recovery_s is not None


def test_no_reaction_and_no_edge_artifacts():
    rx = person_reactions("A", series_for("A", 150, []))
    assert [r for r in rx if r.gsr_z > 5] == []  # tiny noise events may exist; no large fake ones


def test_moving_average_does_not_sag_at_edges():
    x = np.full(100, -450.0)
    assert np.allclose(_moving_average(x, 10), -450.0)


def test_finger_off_marks_ppg_poor():
    rows = synth_rows("B", 150, [PlannedReaction(70, 1.4, 12, 90)], START, 1)
    rows = [{**r, "ir": 1000} if r["type"] == "ppg" else r for r in rows]
    (r,) = person_reactions("B", device_series(rows, START, 10**9))
    assert "ppg_poor" in r.quality and r.hr_delta_bpm is None


def test_coverage_flags_missing_data():
    empty = {"gsr": {"t": [], "adc": []}, "ppg": {"t": [], "ir": []}}
    assert coverage(empty)["usable"] is False


def rx(person, t_ms):
    return Reaction(person, t_ms, 5.0, 30.0, 10.0, 8.0, 60.0, True, ())


SEGS = [
    {"id": 0, "start_ms": 0, "end_ms": 2000, "speaker": "A", "text": "何回説明すれば"},
    {"id": 1, "start_ms": 3000, "end_ms": 4000, "speaker": "B", "text": "すみません"},
    {"id": 2, "start_ms": 20_000, "end_ms": 22_000, "speaker": "A", "text": "向いてない"},
    {"id": 3, "start_ms": 40_000, "end_ms": 42_000, "speaker": "A", "text": "締め切りを"},
    {"id": 4, "start_ms": 60_000, "end_ms": 62_000, "speaker": "A", "text": "会議室"},
    {"id": 5, "start_ms": 80_000, "end_ms": 82_000, "speaker": "A", "text": "資料ありがとう"},
]
ANALYSIS = {"items": [{"segment_id": 0, "level": 2}, {"segment_id": 2, "level": 3}, {"segment_id": 3, "level": 1}, {"segment_id": 4, "level": 0}, {"segment_id": 5, "level": 0}]}
COV = {"A": {"usable": True}, "B": {"usable": True}}


def test_link_prefers_other_speakers_latest_utterance():
    assert link(rx("B", 3500), SEGS)["id"] == 0  # B's own line is ignored
    assert link(rx("A", 3500), SEGS)["id"] == 1
    assert link(rx("B", 30_000), SEGS) is None


def test_all_fusion_categories():
    reactions = {"A": [rx("A", 61_000)], "B": [rx("B", 1500), rx("B", 41_000), rx("B", 61_500), rx("B", 81_000)]}
    out = fuse(SEGS, ANALYSIS, reactions, COV)
    cats = {r["segment_id"]: r["category"] for r in out["rows"]}
    assert cats[0] == "priority"  # level 2 + listener reacted
    assert cats[2] == "audio_only"  # level 3, no reaction: still a candidate (counterexample C)
    assert cats[3] == "priority"  # level 1 + reaction: promoted to reflection priority
    assert cats[5] == "ask"  # level 0 + reaction: ask, don't accuse
    assert cats[4] == "ask_external"  # A and B together (counterexample D)
    assert cats[1] is None
    rows = {r["segment_id"]: r for r in out["rows"]}
    assert rows[3]["promoted_by_reaction"] is True and rows[0]["promoted_by_reaction"] is False
    assert any("ハラスメントの可能性を示すものではない" in n for n in rows[3]["notes"])
    assert out["sets"] == {"audio": [0, 2], "physiology": [0, 3, 5], "combined": [0, 2, 3, 5]}
    assert out["review_candidates"] == [0, 2, 3]
    display = {r["segment_id"]: r["display_level"] for r in out["rows"]}
    level = {r["segment_id"]: r["level"] for r in out["rows"]}
    assert display[0] == 3 and level[0] == 2  # listener-only reaction: +1 for display, AI level untouched
    assert display[3] == 2 and level[3] == 1
    assert display[5] == 1  # level 0 + reaction -> 1 (still not a candidate)
    assert display[4] == 0  # simultaneous with the speaker: no +1
    assert display[2] == 3  # no reaction: unchanged


def test_display_level_is_capped():
    out = fuse(SEGS, {"items": [{"segment_id": 0, "level": 3}]}, {"A": [], "B": [rx("B", 1500)]}, COV)
    assert out["rows"][0]["display_level"] == 3 and out["rows"][0]["level"] == 3


def test_no_reaction_never_lowers_or_removes():
    with_rx = fuse(SEGS, ANALYSIS, {"A": [], "B": [rx("B", 21_000)]}, COV)
    without = fuse(SEGS, ANALYSIS, {"A": [], "B": []}, COV)
    for out in (with_rx, without):
        assert 0 in out["review_candidates"] and 2 in out["review_candidates"]
        assert {r["segment_id"]: r["level"] for r in out["rows"]}[2] == 3
    assert set(without["review_candidates"]) <= set(with_rx["review_candidates"])


def test_physiology_never_changes_level():
    out = fuse(SEGS, ANALYSIS, {"A": [], "B": [rx("B", 41_000)]}, COV)
    assert {r["segment_id"]: r["level"] for r in out["rows"]}[3] == 1


def test_works_without_ai_and_notes_missing_data():
    out = fuse(SEGS, None, {"A": [], "B": [rx("B", 1500)]}, COV)
    assert out["ai_available"] is False
    assert out["rows"][0]["category"] == "ask"
    no_data = fuse(SEGS, ANALYSIS, {"A": [], "B": []}, {"A": {"usable": True}, "B": {"usable": False}})
    row = next(r for r in no_data["rows"] if r["segment_id"] == 2)
    assert row["category"] == "audio_only"
    assert any("不足" in n for n in row["notes"])


def test_unknown_speaker_is_not_linked():
    segs = [{**SEGS[0], "speaker": None}]
    out = fuse(segs, None, {"A": [], "B": [rx("B", 1500)]}, COV)
    assert out["rows"][0]["category"] is None
    assert any("話者が未設定" in n for n in out["rows"][0]["notes"])
    assert out["unlinked_reactions"][0]["person"] == "B"


def test_simultaneous_window():
    assert mark_simultaneous({"A": [rx("A", 1000)], "B": [rx("B", 3500)]}) == {("A", 1000), ("B", 3500)}
    assert mark_simultaneous({"A": [rx("A", 1000)], "B": [rx("B", 5000)]}) == set()


def phys_for(duration, plan, **kw):
    from server.analysis.physiology import person_physiology

    rows = synth_rows("B", duration, plan, START, 3, **kw)
    return person_physiology("B", device_series(rows, START, 10**9))


def test_usual_is_per_person():
    calm = phys_for(240, [], hr_base=55)
    fast = phys_for(240, [], hr_base=92)
    assert abs(calm.state.profile.hr_median_bpm - 55) < 3
    assert abs(fast.state.profile.hr_median_bpm - 92) < 3
    # a high resting pulse alone is not "different from usual"
    assert [p for p in fast.state.periods if p.signal == "hr"] == []


def test_same_relative_rise_is_found_for_different_resting_pulse():
    for base in (55, 92):
        phys = phys_for(240, [PlannedReaction(100, 0.0, 12, 60)], hr_base=base)
        hr_periods = [p for p in phys.state.periods if p.signal == "hr"]
        assert hr_periods, f"no elevated stretch for resting pulse {base}"
        assert 100_000 <= hr_periods[0].start_ms <= 125_000


def test_pulse_only_reaction_without_gsr():
    phys = phys_for(240, [PlannedReaction(100, 0.0, 12, 60)])
    hr_only = [r for r in phys.reactions if r.source == "hr"]
    assert len(hr_only) == 1
    assert hr_only[0].gsr_z is None and hr_only[0].hr_z >= 2
    assert hr_only[0].to_dict()["source"] == "hr"


def test_gsr_reaction_absorbs_its_own_pulse_rise():
    phys = phys_for(240, [PlannedReaction(100, 1.4, 12, 60)])
    assert [r.source for r in phys.reactions if 95_000 <= r.t_ms <= 130_000] == ["gsr"]
    (r,) = [r for r in phys.reactions if r.source == "gsr" and r.gsr_z > 5]
    assert r.hr_z is not None and r.hr_z >= 2


def test_period_note_on_overlapping_utterance():
    phys = phys_for(240, [PlannedReaction(100, 1.4, 12, 60)])
    segs = [{"id": 0, "start_ms": 99_000, "end_ms": 100_500, "speaker": "A", "text": "x"}]
    out = fuse(segs, None, {"A": [], "B": list(phys.reactions)}, COV, {"B": phys.state})
    assert out["profiles"]["B"]["hr_median_bpm"] is not None
    assert any("普段" in n for n in out["rows"][0]["notes"])


@pytest.mark.parametrize("bpm", [45, 55, 70, 92, 120, 150])
def test_pulse_rate_ignores_dicrotic_bump(bpm):
    from server.analysis.physiology import pulse_rate

    s = device_series(synth_rows("B", 90, [], START, 3, hr_base=bpm), START, 10**9)
    _, hr, _ = pulse_rate(s["ppg"])
    assert abs(np.nanmedian(hr) - bpm) < 3


def test_rest_baseline_keeps_usual_honest_when_most_of_talk_is_tense():
    from server.analysis.physiology import person_physiology

    plan = [PlannedReaction(70, 0.0, 15, 150)]  # pulse up for most of a 240 s session
    series = series_for("B", 240, plan)
    session_ref = person_physiology("B", series)
    rest_ref = person_physiology("B", series, rest_ms=(0, 60_000))
    assert session_ref.state.profile.reference == "session"
    assert rest_ref.state.profile.reference == "rest"
    assert rest_ref.state.profile.hr_median_bpm < session_ref.state.profile.hr_median_bpm
    assert [p for p in rest_ref.state.periods if p.signal == "hr"]
    assert not [p for p in session_ref.state.periods if p.signal == "hr"]  # what the rest stretch fixes
