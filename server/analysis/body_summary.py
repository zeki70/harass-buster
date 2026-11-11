"""What the body data did in this session, per person, so its effect on the result can be read.

Also the stretches with no usable signal (shown as grey on the charts and left out of the analysis)
and the pulse rate (bpm) series, which is easier to read than the raw PPG.
"""

from __future__ import annotations

from itertools import pairwise

import numpy as np

from .physiology import GSR_AROUSAL_SIGN

GAP_MIN_MS = 1000
TREND_WINDOW_S = 30.0
TREND_MIN_COUNTS = 10  # smaller changes are reported as "ほぼ変わらない"


def gaps(times_ms: list[int], start_ms: int, end_ms: int, min_gap_ms: int = GAP_MIN_MS) -> list[list[int]]:
    """[start, end] stretches with no usable sample, including before the first and after the last."""
    if not times_ms:
        return [[start_ms, end_ms]] if end_ms > start_ms else []
    edges = [start_ms, *times_ms, end_ms]
    return [[a, b] for a, b in pairwise(edges) if b - a >= min_gap_ms]


def hr_series(grid_s: np.ndarray, hr: np.ndarray) -> dict:
    return {
        "t": [round(t * 1000) for t in grid_s.tolist()],
        "bpm": [None if np.isnan(v) else round(float(v), 1) for v in hr.tolist()],
    }


def gsr_trend(t_s: np.ndarray, arousal_signed: np.ndarray) -> dict | None:
    """Usable GSR at the start vs the end of the session, in raw ADC terms."""
    ok = ~np.isnan(arousal_signed)
    if ok.sum() < 2:
        return None
    t, adc = t_s[ok], GSR_AROUSAL_SIGN * arousal_signed[ok]
    first = float(np.median(adc[t <= t[0] + TREND_WINDOW_S]))
    last = float(np.median(adc[t >= t[-1] - TREND_WINDOW_S]))
    delta = last - first
    if abs(delta) < TREND_MIN_COUNTS:
        direction = "ほぼ変わらない"
    elif delta * GSR_AROUSAL_SIGN > 0:
        direction = "反応が高まる方向（汗が増える方向）。緊張でも、電極が肌になじむだけでも起きる"
    else:
        direction = "反応が落ち着く方向（汗が減る方向）"
    return {"start_adc": round(first), "end_adc": round(last), "delta_adc": round(delta), "direction": direction}


def summarize(
    person: str,
    rows: list[dict],
    unlinked: list[dict],
    ignored_after_gap: int,
    measured_ratio: float | None,
    coverage: dict,
    periods: list[dict],
    trend: dict | None,
    profile: dict | None,
) -> dict:
    heard = [r for r in rows if r.get("listener") == person]
    own_rx = [x for r in heard for x in r["reactions"] if x["person"] == person]
    return {
        "measured_ratio": None if measured_ratio is None else round(measured_ratio, 3),
        "ppg_contact_ratio": coverage.get("ppg_contact_ratio"),
        "reactions_linked": len(own_rx),
        "reactions_unlinked": sum(1 for x in unlinked if x["person"] == person),
        "reactions_ignored_after_gap": ignored_after_gap,
        "utterances_heard": len(heard),
        "utterances_unmeasured": sum(1 for r in heard if r.get("listener_measured") is False),
        "promoted_by_body": sum(1 for r in heard if r.get("promoted_by_reaction")),
        "raised_by_body": sum(
            1 for r in heard if r.get("display_level") is not None and r.get("level") is not None
            and r["display_level"] > r["level"]
        ),
        "ask_by_body": sum(1 for r in heard if r.get("category") == "ask"),
        "raised_periods": sum(1 for p in periods if p["person"] == person),
        "gsr_trend": trend,
        "usual": profile,
    }
