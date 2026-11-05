"""Live LED rules (PROJECT_SPEC §7.5): count of overlapping signs, shown to the other person."""

import math

import pytest

from server.live.detectors import GsrDetector, LoudnessDetector, block_dbfs
from server.live.feedback import BODY_COOLDOWN_MS, LED_HOLD_MS, MAX_LEDS, LiveFeedback


def fresh(*opted_in):
    return LiveFeedback.start(opted_in)


def test_button_lights_the_other_persons_led():
    state = fresh().press_button("B", 1000)
    assert state.led_counts(1000) == {"A": 1, "B": 0}


def test_led_goes_out_after_hold():
    state = fresh().press_button("B", 1000)
    assert state.led_counts(1000 + LED_HOLD_MS - 1)["A"] == 1
    assert state.led_counts(1000 + LED_HOLD_MS)["A"] == 0


def test_repeated_button_never_counts_twice():
    state = fresh().press_button("B", 1000).press_button("B", 1500)
    assert state.led_counts(1500)["A"] == 1


def test_three_signs_light_three_leds():
    state = fresh("B").press_button("B", 1000).voice_signal(1000)
    state, accepted = state.body_signal("B", 1000)
    assert accepted
    assert state.led_counts(1000) == {"A": MAX_LEDS, "B": 1}


def test_voice_counts_for_both_because_the_speaker_is_unknown_live():
    assert fresh().voice_signal(1000).led_counts(1000) == {"A": 1, "B": 1}


def test_body_is_ignored_without_opt_in():
    state, accepted = fresh().body_signal("B", 1000)
    assert not accepted
    assert state.led_counts(1000) == {"A": 0, "B": 0}


def test_opting_out_turns_the_body_sign_off_at_once():
    state, _ = fresh("B").body_signal("B", 1000)
    state = state.set_body_opt_in("B", False)
    assert state.led_counts(1000)["A"] == 0
    assert state.body_opt_in == {"A": False, "B": False}


def test_opting_out_and_back_in_does_not_skip_the_cooldown():
    state, _ = fresh("B").body_signal("B", 1000)
    state = state.set_body_opt_in("B", False).set_body_opt_in("B", True)
    _, accepted = state.body_signal("B", 2000)
    assert not accepted


def test_body_does_not_retrigger_during_cooldown():
    state, _ = fresh("B").body_signal("B", 1000)
    end = 1000 + LED_HOLD_MS
    _, accepted = state.body_signal("B", end + BODY_COOLDOWN_MS - 1)
    assert not accepted
    _, accepted = state.body_signal("B", end + BODY_COOLDOWN_MS)
    assert accepted


def test_seeing_the_led_cannot_feed_back_into_a_body_sign():
    state = fresh("A").press_button("B", 1000)  # A sees the LED, and may react to it
    end = 1000 + LED_HOLD_MS
    _, accepted = state.body_signal("A", 2000)
    assert not accepted
    _, accepted = state.body_signal("A", end + BODY_COOLDOWN_MS)
    assert accepted


def test_voice_does_not_block_the_listeners_body_sign():
    state, accepted = fresh("B").voice_signal(1000).body_signal("B", 3000)
    assert accepted
    assert state.led_counts(3000)["A"] == 2


def test_state_is_not_mutated():
    before = fresh()
    before.press_button("B", 1000)
    assert before.led_counts(1000) == {"A": 0, "B": 0}


def test_unknown_person_is_rejected():
    with pytest.raises(ValueError):
        fresh().press_button("C", 1000)


# ---- detectors ------------------------------------------------------------
def feed_gsr(detector, values, start_ms=0):
    fired = []
    for i, adc in enumerate(values):
        t = start_ms + i * 100
        detector, hit = detector.observe(adc)
        if hit:
            fired.append(t)
    return detector, fired


def steady(n, level=500):
    return [level + (i % 3) - 1 for i in range(n)]


def test_gsr_fires_once_on_a_drop_after_warmup():
    _, fired = feed_gsr(GsrDetector(), steady(400) + [440] * 40)
    assert len(fired) == 1
    assert fired[0] >= 400 * 100


def test_gsr_stays_quiet_on_a_steady_signal():
    assert feed_gsr(GsrDetector(), steady(800))[1] == []


def test_gsr_stays_quiet_during_warmup():
    assert feed_gsr(GsrDetector(), steady(100) + [440] * 40)[1] == []


def test_gsr_rise_is_not_arousal_under_the_current_sign():
    assert feed_gsr(GsrDetector(), steady(400) + [560] * 40)[1] == []


def test_detached_sensor_is_not_a_reaction():
    values = steady(400) + [0] * 30 + steady(50, level=440)
    assert feed_gsr(GsrDetector(), values)[1] == []


def test_gsr_keeps_firing_on_repeated_reactions():
    """An earlier reaction in the window must not hide the next one."""
    period, n = 450, 2700  # one reaction every 45 s at 10 Hz
    values = []
    for i in range(n):
        since = (i % period - 20) / 10
        drop = 60 * (1 - math.exp(-since / 1.5)) * math.exp(-since / 20) if since >= 0 else 0
        values.append(int(500 - drop) + i % 3 - 1)
    _, fired = feed_gsr(GsrDetector(), values)
    expected = [k * period * 100 for k in range(1, n // period)]
    assert [any(0 <= f - e <= 8000 for f in fired) for e in expected] == [True] * len(expected)
    assert len(fired) == len(expected)


def test_gsr_ignores_slow_drift():
    values = [int(500 - i * 0.02) + i % 3 - 1 for i in range(3000)]
    assert feed_gsr(GsrDetector(), values)[1] == []


def feed_level(detector, levels, step_ms=100):
    fired = []
    for i, db in enumerate(levels):
        detector, hit = detector.observe(i * step_ms, db)
        if hit:
            fired.append(i)
    return detector, fired


def test_loudness_fires_once_when_speech_gets_much_louder():
    _, fired = feed_level(LoudnessDetector(), [-30.0] * 100 + [-18.0] * 20)
    assert len(fired) == 1


def test_loudness_ignores_silence_and_a_single_spike():
    levels = [-30.0] * 100 + [-70.0] * 20 + [-15.0] + [-30.0] * 20
    assert feed_level(LoudnessDetector(), levels)[1] == []


def test_loudness_needs_enough_speech_first():
    assert feed_level(LoudnessDetector(), [-30.0] * 10 + [-10.0] * 10)[1] == []


def test_block_dbfs():
    full_scale = (32767).to_bytes(2, "little", signed=True) * 100
    assert block_dbfs(full_scale) == pytest.approx(0.0, abs=0.01)
    assert block_dbfs(b"\x00\x00" * 100) < -90
    assert block_dbfs(b"") < -90
