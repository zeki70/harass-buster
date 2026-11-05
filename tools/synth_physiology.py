"""Fabricated GSR/PPG streams with reactions placed at chosen times. DEMO/TEST DATA ONLY.

Used by tools/tts_scenario.py --with-physiology so the whole pipeline can be shown without
hardware. The reactions are what the script author *decided* to put there; they say nothing
about how real people respond.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

GSR_HZ = 10
PPG_HZ = 50
DEVICE_MS_AT_SESSION_START = 5000
NETWORK_DELAY_MS = 30


@dataclass(frozen=True)
class PlannedReaction:
    t_s: float  # stimulus time (session seconds)
    gsr_strength: float  # ~1.0 = clear phasic response
    hr_delta_bpm: float
    sustain_s: float  # how long the heart-rate rise lasts before recovering


def _scr(x: float) -> float:
    """Phasic skin-conductance shape: ~1.5 s latency, fast rise, ~15 s decay."""
    x -= 1.5
    return 0.0 if x < 0 else (1 - math.exp(-x / 1.0)) * math.exp(-x / 15.0)


def _hr_shape(x: float, sustain: float) -> float:
    if x < 0:
        return 0.0
    rise = 1 - math.exp(-x / 8.0)
    return rise if x < sustain else rise * math.exp(-(x - sustain) / 20.0)


def synth_rows(
    person: str,
    duration_s: float,
    reactions: list[PlannedReaction],
    session_start_ms: int,
    seed: int,
    hr_base: float | None = None,
    gsr_base: float | None = None,
) -> list[dict]:
    rng = random.Random(seed)
    gsr_base = gsr_base if gsr_base is not None else 450 + rng.uniform(-30, 30)
    hr_base = hr_base if hr_base is not None else 68 + rng.uniform(-5, 5)
    boot = f"{person}-synth"
    rows: list[dict] = []
    seq = 0
    phase = 0.0
    n = int(duration_s * PPG_HZ)
    for i in range(n):
        t = i / PPG_HZ
        hr = hr_base + 1.5 * math.sin(t / 9) + sum(r.hr_delta_bpm * _hr_shape(t - r.t_s, r.sustain_s) for r in reactions)
        phase = (phase + hr / 60 / PPG_HZ) % 1.0
        pulse = math.exp(-((phase - 0.15) ** 2) / 0.004) + 0.35 * math.exp(-((phase - 0.45) ** 2) / 0.01)
        ir = 110_000 + 1500 * pulse + 200 * math.sin(t / 7) + rng.gauss(0, 30)
        rows.append(_row(boot, seq, t, session_start_ms, type="ppg", ir=int(ir), red=int(ir * 0.93)))
        seq += 1
        if i % (PPG_HZ // GSR_HZ) == 0:
            arousal = sum(r.gsr_strength * _scr(t - r.t_s) for r in reactions)
            adc = gsr_base + 8 * math.sin(t / 60) - 35 * arousal + rng.gauss(0, 1.0)
            rows.append(_row(boot, seq, t, session_start_ms, type="gsr", adc=int(round(adc))))
            seq += 1
    return rows


def _row(boot: str, seq: int, t_s: float, session_start_ms: int, **values) -> dict:
    device_ms = DEVICE_MS_AT_SESSION_START + round(t_s * 1000)
    return {
        "recv_unix_ms": session_start_ms + round(t_s * 1000) + NETWORK_DELAY_MS,
        "boot_id": boot,
        "pi_received_unix_ms": None,
        "seq": seq,
        "device_ms": device_ms,
        **values,
    }
