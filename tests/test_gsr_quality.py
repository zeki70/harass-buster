"""GSR off-skin plateau and NaN handling, modelled on the 2026-11-05 real recording (s20261105-140609)."""

import numpy as np

from server.analysis.gsr_quality import (
    crosses_recontact,
    gsr_jump_mask,
    gsr_off_mask,
    nan_moving_average,
    recontact_times,
)
from server.analysis.physiology import GSR_HZ, gsr_events, gsr_signal
from server.analysis.pipeline import usable_rest

RNG = np.random.default_rng(0)


def worn(n, level=834.0):
    return level + RNG.normal(0, 1.0, n)


def plateau(n, level=928.0):
    return np.round(level + RNG.integers(-1, 3, n)).astype(float)


def test_plateau_at_the_session_maximum_is_masked_with_a_guard():
    adc = np.concatenate([worn(600), plateau(300), worn(600)])
    mask = gsr_off_mask(adc, GSR_HZ)
    assert mask[600:900].all()
    assert mask[900:930].all()  # 3 s guard after re-contact
    assert not mask[:590].any() and not mask[940:].any()


def test_short_peaks_alone_are_not_an_off_plateau():
    adc = worn(1500)
    adc[700:710] = 900  # one second near the max: could be real, keep it
    assert not gsr_off_mask(adc, GSR_HZ).any()


def test_flat_signal_without_a_distinct_ceiling_is_kept():
    adc = worn(1500)  # max is only a few counts above the median
    assert not gsr_off_mask(adc, GSR_HZ).any()


def test_nan_moving_average_ignores_gaps_instead_of_filling_them():
    x = np.array([1.0, 1.0, np.nan, np.nan, 3.0, 3.0])
    out = nan_moving_average(x, 3)
    assert out[0] == 1.0 and out[5] == 3.0
    assert np.isnan(nan_moving_average(np.array([np.nan] * 4), 3)).all()


def test_returning_from_the_plateau_is_not_a_reaction():
    """Off-skin (928) -> back on (834) is a drop in ADC, which reads as arousal if not masked."""
    adc = np.concatenate([worn(900), plateau(250), worn(900), plateau(250), worn(900)])
    t_ms = (np.arange(adc.size) * 100).tolist()
    t, s = gsr_signal({"t": t_ms, "adc": adc.tolist()})
    recontact_s = (115.0, 230.0)  # where the plateaus end
    onsets = [e[0] for e in gsr_events(t, s)]
    assert not [o for o in onsets for r in recontact_s if r - 8 <= o <= r + 8], onsets


def test_a_real_looking_response_is_still_found_next_to_a_plateau():
    adc = np.concatenate([worn(900), plateau(250), worn(1200)])
    adc[1600:1640] -= np.linspace(0, 25, 40)  # sweat: ADC drops
    adc[1640:1700] -= 25 - np.linspace(0, 25, 60)
    t_ms = (np.arange(adc.size) * 100).tolist()
    t, s = gsr_signal({"t": t_ms, "adc": adc.tolist()})
    onsets = [e[0] for e in gsr_events(t, s)]
    assert any(155 <= o <= 162 for o in onsets), onsets


def test_rest_marked_too_late_is_not_used_as_usual():
    # 2026-11-05: the rest button was pressed at 795 s of an 859 s session
    assert usable_rest({"start_ms": 0, "end_ms": 795_883}) is None
    assert usable_rest({"start_ms": 0, "end_ms": 120_000}) == (0, 120_000)
    assert usable_rest({"start_ms": 0, "end_ms": 10_000}) is None  # too short to be "usual"
    assert usable_rest(None) is None


def test_contact_jumps_are_masked_but_a_skin_response_is_not():
    adc = worn(600)
    adc[300] = 760  # 74 counts in 0.1 s, as when the fingers were put back on 2026-11-05
    mask = gsr_jump_mask(adc, GSR_HZ)
    assert mask[280:321].all() and not mask[:278].any() and not mask[323:].any()
    sweat = worn(600)
    sweat[300:330] -= np.linspace(0, 25, 30)  # 25 counts over 3 s...
    sweat[330:430] -= np.linspace(25, 0, 100)  # ...and slowly back
    assert not gsr_jump_mask(sweat, GSR_HZ).any()


def test_recontact_times_and_level_periods_after_them():
    t = np.arange(0, 100, 0.1)
    s = np.ones(t.size)
    s[300:350] = np.nan  # 5 s without skin signal
    s[600:605] = np.nan  # 0.5 s: too short to count as re-contact
    assert recontact_times(t, s) == [35.0]
    assert crosses_recontact(60.0, 90.0, [35.0])  # starts within a minute after
    assert crosses_recontact(10.0, 50.0, [35.0])  # spans it
    assert not crosses_recontact(100.0, 130.0, [35.0])


def _with_response_at(sample):
    from server.analysis.physiology import person_physiology

    adc = np.concatenate([worn(900), plateau(250), worn(1500)])
    adc[sample:sample + 30] -= np.linspace(0, 30, 30)
    adc[sample + 30:sample + 150] -= np.linspace(30, 0, 120)
    t_ms = (np.arange(adc.size) * 100).tolist()
    series = {"gsr": {"t": t_ms, "adc": adc.tolist()}, "ppg": {"t": [], "ir": []}}
    return person_physiology("B", series)


def test_reaction_soon_after_the_signal_returns_is_ignored():
    # the signal returns at ~118 s (plateau ends at 115 s + 3 s guard); a response at ~123 s
    phys = _with_response_at(1230)
    assert not [r for r in phys.reactions if 118_000 <= r.t_ms <= 128_000]
    assert any(118_000 <= t <= 128_000 for t in phys.ignored_after_gap_ms)


def test_reaction_later_after_the_signal_returns_is_marked():
    phys = _with_response_at(1350)  # ~135 s: 17 s after the signal returned
    rx = [r for r in phys.reactions if 130_000 <= r.t_ms <= 140_000]
    assert rx and "gsr_settling" in rx[0].quality
