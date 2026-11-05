"""Each person's "usual" over the whole conversation, and the stretches that differ from it.

People differ (resting pulse 55 vs 85 bpm, skin conductance by a factor of 10), so a fixed
threshold is meaningless. Everything here is relative to the same person's own session:
median as "usual", robust spread (1.4826 * MAD) as "how much this person normally varies".

If the session has a marked resting stretch at the start (manifest "baseline", PROJECT_SPEC §7.2),
"usual" comes from that stretch. Otherwise the whole conversation is used, with the caveat that
a mostly tense conversation makes "usual" tense too.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

STATE_Z = 2.0  # UNVERIFIED: "different from usual" above this robust z
STATE_MIN_S = 15.0  # ...for at least this long
STATE_SMOOTH_S = 10
HR_MIN_SD_BPM = 1.0  # floor so a very steady person doesn't turn 1 bpm into z=5
EDA_MIN_SD = 1.0  # ADC units
EDA_HZ = 10


@dataclass(frozen=True)
class Profile:
    reference: str  # "rest" | "session"
    hr_median_bpm: float | None
    hr_spread_bpm: float | None
    eda_median: float | None
    eda_spread: float | None

    def to_dict(self) -> dict:
        def r(v):
            return None if v is None else round(v, 1)

        return {
            "reference": self.reference,
            "hr_median_bpm": r(self.hr_median_bpm),
            "hr_spread_bpm": r(self.hr_spread_bpm),
            "eda_median": r(self.eda_median),
            "eda_spread": r(self.eda_spread),
        }


@dataclass(frozen=True)
class Period:
    person: str
    signal: str  # "hr" | "eda"
    start_ms: int
    end_ms: int
    peak_z: float

    def to_dict(self) -> dict:
        return {
            "person": self.person,
            "signal": self.signal,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "peak_z": round(self.peak_z, 1),
        }


def robust_center_spread(x: np.ndarray, floor: float) -> tuple[float, float] | None:
    v = x[~np.isnan(x)]
    if v.size < 10:
        return None
    med = float(np.median(v))
    return med, max(1.4826 * float(np.median(np.abs(v - med))), floor)


def _smooth(x: np.ndarray, n: int) -> np.ndarray:
    if n <= 1 or len(x) < n:
        return x.copy()
    valid = ~np.isnan(x)
    k = np.ones(n)
    num = np.convolve(np.where(valid, x, 0.0), k, mode="same")
    den = np.convolve(valid.astype(float), k, mode="same")
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(den > 0, num / den, np.nan)


def zscore(
    x: np.ndarray, floor: float, t_s: np.ndarray | None = None, ref: tuple[float, float] | None = None
) -> tuple[np.ndarray, tuple[float, float] | None, bool]:
    """z against the reference window if it has enough data, else against the whole series.
    Returns (z, (center, spread), used_reference)."""
    if ref is not None and t_s is not None:
        in_ref = (t_s >= ref[0]) & (t_s < ref[1])
        cs = robust_center_spread(x[in_ref], floor)
        if cs is not None:
            return (x - cs[0]) / cs[1], cs, True
    cs = robust_center_spread(x, floor)
    if cs is None:
        return np.full(x.shape, np.nan), None, False
    med, sd = cs
    return (x - med) / sd, cs, False


def elevated_runs(t_s: np.ndarray, z: np.ndarray, min_s: float = STATE_MIN_S) -> list[tuple[float, float, float]]:
    """(start_s, end_s, peak_z) for runs where z >= STATE_Z lasting at least min_s."""
    mask = np.nan_to_num(z, nan=-np.inf) >= STATE_Z
    out, i = [], 0
    while i < len(mask):
        if not mask[i]:
            i += 1
            continue
        j = i
        while j + 1 < len(mask) and mask[j + 1]:
            j += 1
        if t_s[j] - t_s[i] >= min_s:
            out.append((float(t_s[i]), float(t_s[j]), float(np.nanmax(z[i : j + 1]))))
        i = j + 1
    return out


@dataclass(frozen=True)
class PersonState:
    profile: Profile
    periods: tuple[Period, ...]
    hr_t: np.ndarray
    hr_z: np.ndarray


def person_state(
    person: str,
    eda_t: np.ndarray,
    eda_s: np.ndarray,
    hr_t: np.ndarray,
    hr: np.ndarray,
    rest_s: tuple[float, float] | None = None,
) -> PersonState:
    """eda_s: arousal-signed, lightly smoothed EDA. hr: 1 Hz pulse rate (NaN = unknown).
    rest_s: (start, end) seconds of the resting stretch, if one was marked."""
    hr_s = _smooth(hr, STATE_SMOOTH_S) if hr.size else hr
    hr_z, hr_cs, hr_ref = zscore(hr_s, HR_MIN_SD_BPM, hr_t, rest_s) if hr.size else (hr, None, False)
    tonic = _smooth(eda_s, STATE_SMOOTH_S * EDA_HZ) if eda_s.size else eda_s
    eda_z, eda_cs, eda_ref = zscore(tonic, EDA_MIN_SD, eda_t, rest_s) if eda_s.size else (eda_s, None, False)
    periods = [
        Period(person, "hr", round(a * 1000), round(b * 1000), pz) for a, b, pz in elevated_runs(hr_t, hr_z)
    ] + [
        Period(person, "eda", round(a * 1000), round(b * 1000), pz) for a, b, pz in elevated_runs(eda_t, eda_z)
    ]
    profile = Profile(
        reference="rest" if (hr_ref or eda_ref) else "session",
        hr_median_bpm=None if hr_cs is None else hr_cs[0],
        hr_spread_bpm=None if hr_cs is None else hr_cs[1],
        # report EDA in raw ADC terms (undo the arousal sign) so it matches the waveform
        eda_median=None if eda_cs is None else abs(eda_cs[0]),
        eda_spread=None if eda_cs is None else eda_cs[1],
    )
    return PersonState(profile, tuple(sorted(periods, key=lambda p: p.start_ms)), hr_t, hr_z)


def mean_z(t_s: np.ndarray, z: np.ndarray, a: float, b: float) -> float | None:
    seg = z[(t_s >= a) & (t_s < b)]
    seg = seg[~np.isnan(seg)]
    return None if seg.size < 5 else float(seg.mean())
