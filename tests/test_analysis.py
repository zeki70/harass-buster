import numpy as np

from server.analysis.align import (
    Turn,
    Word,
    build_utterances,
    cluster_to_label,
    speaker_of,
)
from server.analysis.classifier import (
    Judgement,
    UtteranceJudgement,
    build_prompt,
    to_analysis,
)
from server.analysis.prosody import SR, frame_dbfs, relative_loudness, utterance_level
from server.analysis_api import swapped_speakers, with_recomputed_loudness


def test_words_split_into_utterances_at_speaker_change():
    words = [Word(0.0, 0.4, "何回"), Word(0.4, 0.9, "説明すれば"), Word(1.0, 1.4, "すみ"), Word(1.4, 1.8, "ません")]
    turns = [Turn(0.0, 0.95, 1), Turn(0.95, 2.0, 0)]
    utts = build_utterances(words, turns)
    assert [(u.text, u.cluster) for u in utts] == [("何回説明すれば", 1), ("すみません", 0)]
    assert cluster_to_label(utts) == {1: "A", 0: "B"}  # first to speak is A


def test_same_speaker_long_pause_starts_new_utterance():
    words = [Word(0.0, 0.5, "はい"), Word(2.0, 2.5, "では")]
    utts = build_utterances(words, [Turn(0, 3, 0)])
    assert len(utts) == 2


def test_overlap_flag_when_other_speaker_talks_at_same_time():
    words = [Word(5.0, 6.0, "じゃあ決まりね")]
    turns = [Turn(4.0, 5.6, 1), Turn(5.0, 6.0, 0)]
    (u,) = build_utterances(words, turns)
    assert u.cluster == 0 and u.overlap is True


def test_word_without_overlapping_turn_goes_to_nearest():
    assert speaker_of(Word(3.0, 3.1, "x"), [Turn(0, 1, 0), Turn(3.2, 4, 1)]) == 1
    assert speaker_of(Word(0, 1, "x"), []) is None


def test_no_turns_means_unknown_speaker():
    (u,) = build_utterances([Word(0, 1, "あ")], [])
    assert u.cluster is None and u.overlap is False


def _tone(seconds, amp):
    t = np.arange(int(seconds * SR)) / SR
    return (amp * np.sin(2 * np.pi * 200 * t)).astype(np.float32)


def test_loudness_relative_to_own_speaker():
    audio = np.concatenate([_tone(1, 0.05), _tone(1, 0.05), _tone(1, 0.2)])
    db = frame_dbfs(audio)
    levels = [utterance_level(db, 0, 1), utterance_level(db, 1, 2), utterance_level(db, 2, 3)]
    rel = relative_loudness(levels, ["A", "A", "A"])
    assert rel[0] == 0.0
    assert 11 < rel[2] < 13  # 4x amplitude = +12 dB


def test_loudness_is_not_compared_across_speakers():
    rel = relative_loudness([-30.0, -10.0], ["A", "B"])
    assert rel == [0.0, 0.0]


def test_silence_has_no_level():
    db = frame_dbfs(np.zeros(SR, dtype=np.float32))
    assert utterance_level(db, 0, 1) is None


SEGS = [
    {"id": 0, "start_ms": 0, "end_ms": 1000, "text": "何回説明すれば分かるの？", "speaker": "A", "loud_db": 7.0, "overlap": False},
    {"id": 1, "start_ms": 1500, "end_ms": 2000, "text": "すみません", "speaker": "B", "loud_db": 0.0, "overlap": False},
]


def test_to_analysis_threshold_and_unknown_ids():
    j = Judgement(
        items=[
            UtteranceJudgement(segment_id=0, level=2, types=["mental_attack"], quote="何回説明すれば分かるの"),
            UtteranceJudgement(segment_id=1, level=0),
            UtteranceJudgement(segment_id=99, level=3),  # hallucinated id is dropped
        ]
    )
    a = to_analysis(j, SEGS, "test")
    assert a["candidates"] == [0]
    assert [i["segment_id"] for i in a["items"]] == [0, 1]
    assert a["missing_segment_ids"] == []


def test_missing_judgements_are_reported():
    a = to_analysis(Judgement(items=[UtteranceJudgement(segment_id=0, level=1)]), SEGS, "test")
    assert a["missing_segment_ids"] == [1]
    assert a["candidates"] == []


def test_prompt_contains_rubric_roles_and_fences_transcript():
    prompt = build_prompt(SEGS, {"A": "上司役", "B": "部下役"}, "RUBRIC-TEXT")
    assert "RUBRIC-TEXT" in prompt
    assert "A = 上司役" in prompt
    assert prompt.index("<transcript>") < prompt.index("何回説明すれば分かるの？") < prompt.index("</transcript>")
    assert '"loud_db": 7.0' in prompt


def test_speaker_swap_and_loudness_recompute():
    t = {"segments": [
        {"id": 0, "speaker": "A", "level_dbfs": -20.0},
        {"id": 1, "speaker": "A", "level_dbfs": -30.0},
        {"id": 2, "speaker": "B", "level_dbfs": -25.0},
    ]}
    swapped = swapped_speakers(t)
    assert [s["speaker"] for s in swapped["segments"]] == ["B", "B", "A"]
    assert t["segments"][0]["speaker"] == "A"  # original untouched
    recomputed = with_recomputed_loudness({"segments": [{**t["segments"][0], "speaker": "B"}, *t["segments"][1:]]})
    assert recomputed["segments"][0]["loud_db"] == 2.5  # vs B's median (-22.5)
