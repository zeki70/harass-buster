"""Gaps, pulse-rate series and the per-person summary of what the body data did."""

import numpy as np

from server.analysis.body_summary import gaps, gsr_trend, hr_series, summarize


def test_gaps_include_start_middle_and_end():
    times = list(range(2000, 10_000, 100)) + list(range(28_700, 40_000, 100))
    assert gaps(times, 0, 45_000) == [[0, 2000], [9900, 28700], [39900, 45000]]
    assert gaps([], 0, 5000) == [[0, 5000]]


def test_hr_series_keeps_unknown_as_null():
    out = hr_series(np.array([0.0, 1.0]), np.array([70.04, np.nan]))
    assert out == {"t": [0, 1000], "bpm": [70.0, None]}


def test_gsr_falling_adc_reads_as_rising_response():
    # 2026-11-11 recording: GSR fell from ~450 to ~360 over two minutes
    t = np.arange(0, 120, 0.1)
    adc = np.linspace(450, 360, t.size)
    trend = gsr_trend(t, -adc)  # arousal-signed, as gsr_signal returns it
    assert -75 < trend["delta_adc"] < -60 and "高まる方向" in trend["direction"]
    flat = gsr_trend(t, -np.full(t.size, 400.0))
    assert flat["direction"] == "ほぼ変わらない"


def test_summary_counts_only_the_persons_own_rows():
    rows = [
        {"listener": "A", "level": 1, "display_level": 2, "promoted_by_reaction": True, "category": "priority",
         "listener_measured": True, "reactions": [{"person": "A"}]},
        {"listener": "A", "level": 0, "display_level": 0, "promoted_by_reaction": False, "category": None,
         "listener_measured": False, "reactions": []},
        {"listener": "B", "level": 3, "display_level": 3, "promoted_by_reaction": False, "category": "audio_only",
         "listener_measured": None, "reactions": []},
    ]
    s = summarize("A", rows, [{"person": "A"}, {"person": "B"}], 1, 0.8, {"ppg_contact_ratio": 0.9}, [], None, None)
    assert s["utterances_heard"] == 2 and s["utterances_unmeasured"] == 1
    assert s["reactions_linked"] == 1 and s["reactions_unlinked"] == 1 and s["reactions_ignored_after_gap"] == 1
    assert s["promoted_by_body"] == 1 and s["raised_by_body"] == 1 and s["measured_ratio"] == 0.8
