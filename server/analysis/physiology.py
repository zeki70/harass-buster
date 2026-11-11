"""GSR / PPG reaction features, each relative to the same person's own signal (PROJECT_SPEC §7.2).

- GSR: short-latency phasic response ("did the person react right after this?")
- PPG -> pulse rate: slower change and recovery over the following minute ("did it persist?")

Nothing here measures discomfort or harassment. All thresholds are UNVERIFIED defaults
that must be tuned on real recordings (docs/TASKS.md Phase 5).
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from ..stats import GSR_SATURATION_HIGH, GSR_SATURATION_LOW, PPG_FINGER_OFF_IR
from .baseline import PersonState, mean_z, person_state
from .gsr_quality import (
    crosses_recontact,
    gsr_jump_mask,
    gsr_off_mask,
    nan_moving_average,
    recontact_times,
)

# Grove GSR: higher ADC = higher skin resistance = LOWER conductance, so arousal lowers ADC.
# Flip here if the member's wiring turns out to report the opposite direction.
GSR_AROUSAL_SIGN = -1
GSR_HZ = 10
STEP_S = 0.5
GSR_PRE_S = 1.0
GSR_LATENCY_MIN_S, GSR_LATENCY_MAX_S = 1.0, 6.0
GSR_Z_THRESHOLD = 3.0  # robust z against this person's own session distribution
EVENT_MIN_GAP_S = 8.0
RECOVERY_CAP_S = 300.0

HR_PRE_S = 30.0
HR_POST_START_S, HR_POST_END_S = 5.0, 65.0
HR_SUSTAINED_BPM = 5.0
HR_MIN_BPM, HR_MAX_BPM = 40.0, 180.0
PPG_MIN_VALID_FRACTION = 0.7
# Pulse-only reactions (no GSR event): pulse rises ~5-15 s after a stimulus, so the onset is
# estimated this long before the start of the "higher than usual" stretch.
HR_ONLY_LEAD_S = 10.0
GSR_SETTLE_S = 30.0  # reactions this soon after the signal came back are marked...
GSR_IGNORE_AFTER_GAP_S = 10.0  # ...and this soon they are ignored: the value is still jumping back (2026-11-11)
HR_ONLY_MERGE_S = 15.0  # a GSR event this close to the stretch already covers it


@dataclass(frozen=True)
class Reaction:
    person: str
    t_ms: int  # onset (session ms)
    gsr_z: float | None  # None for a pulse-only reaction
    gsr_amp: float | None
    gsr_recovery_s: float | None
    hr_delta_bpm: float | None
    hr_recovery_s: float | None
    hr_sustained: bool | None
    quality: tuple[str, ...]
    hr_z: float | None = None  # mean pulse in the following minute vs this person's usual
    source: str = "gsr"  # "gsr" | "hr"

    def to_dict(self) -> dict:
        return {
            "person": self.person,
            "t_ms": self.t_ms,
            "source": self.source,
            "gsr_z": None if self.gsr_z is None else round(self.gsr_z, 1),
            "gsr_amp": None if self.gsr_amp is None else round(self.gsr_amp, 1),
            "hr_z": None if self.hr_z is None else round(self.hr_z, 1),
            "gsr_recovery_s": None if self.gsr_recovery_s is None else round(self.gsr_recovery_s),
            "hr_delta_bpm": None if self.hr_delta_bpm is None else round(self.hr_delta_bpm, 1),
            "hr_recovery_s": None if self.hr_recovery_s is None else round(self.hr_recovery_s),
            "hr_sustained": self.hr_sustained,
            "quality": list(self.quality),
        }


def _moving_average(x: np.ndarray, n: int) -> np.ndarray:
    """Centered mean; near the edges it averages only the samples that exist (no zero padding,
    which would otherwise create a fake 'reaction' at the start/end of every session)."""
    if n <= 1 or len(x) < n:
        return x.copy()
    kernel = np.ones(n)
    return np.convolve(x, kernel, mode="same") / np.convolve(np.ones_like(x), kernel, mode="same")


def _grid(t_ms: list[int], values: list[float], hz: float) -> tuple[np.ndarray, np.ndarray]:
    """Resample irregular samples onto a regular grid (seconds); gaps > 1 s become NaN."""
    t = np.asarray(t_ms, dtype=float) / 1000
    v = np.asarray(values, dtype=float)
    if len(t) < 2:
        return np.array([]), np.array([])
    grid = np.arange(t[0], t[-1], 1 / hz)
    out = np.interp(grid, t, v)
    gap_idx = np.searchsorted(t, grid)
    gap_idx = np.clip(gap_idx, 1, len(t) - 1)
    out[(t[gap_idx] - t[gap_idx - 1]) > 1.0] = np.nan
    return grid, out


def _window(t: np.ndarray, x: np.ndarray, a: float, b: float) -> np.ndarray:
    seg = x[(t >= a) & (t < b)]
    return seg[~np.isnan(seg)]


# ---------- GSR ---------------------------------------------------------------
def gsr_unusable(adc: np.ndarray) -> np.ndarray:
    """Saturated, the off-skin ceiling, or contact jumps (gsr_quality). Left out, never filled in:
    filling them with the median made a step that the detector could read as a reaction."""
    with np.errstate(invalid="ignore"):
        saturated = (adc <= GSR_SATURATION_LOW) | (adc >= GSR_SATURATION_HIGH)
    return saturated | gsr_off_mask(adc, GSR_HZ) | gsr_jump_mask(adc, GSR_HZ)


def gsr_signal(gsr: dict) -> tuple[np.ndarray, np.ndarray]:
    """Arousal-signed, smoothed GSR on a 10 Hz grid. NaN where there is no usable skin signal."""
    t, adc = _grid(gsr["t"], gsr["adc"], GSR_HZ)
    if t.size == 0:
        return t, adc
    s = GSR_AROUSAL_SIGN * adc
    s[gsr_unusable(adc)] = np.nan
    return t, nan_moving_average(s, GSR_HZ)


def gsr_scores(t: np.ndarray, s: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For each step: response amplitude (max after latency - level before) and its robust z."""
    if t.size == 0:
        return np.array([]), np.array([]), np.array([])
    steps = np.arange(t[0] + GSR_PRE_S, t[-1] - GSR_LATENCY_MAX_S, STEP_S)
    amps = np.full(steps.shape, np.nan)
    for i, st in enumerate(steps):
        pre = _window(t, s, st - GSR_PRE_S, st)
        post = _window(t, s, st + GSR_LATENCY_MIN_S, st + GSR_LATENCY_MAX_S)
        if pre.size and post.size:
            amps[i] = post.max() - pre.mean()
    valid = amps[~np.isnan(amps)]
    if valid.size < 10:
        return steps, amps, np.full(steps.shape, np.nan)
    med = np.median(valid)
    mad = 1.4826 * np.median(np.abs(valid - med)) + 1e-6
    return steps, amps, (amps - med) / mad


def _recovery(t: np.ndarray, s: np.ndarray, onset: float, amp: float) -> float | None:
    """Seconds from peak until the signal falls back below onset level + half the amplitude."""
    pre = _window(t, s, onset - GSR_PRE_S, onset)
    if not pre.size or amp <= 0:
        return None
    base = pre.mean()
    after = (t >= onset + GSR_LATENCY_MIN_S) & (t <= onset + GSR_LATENCY_MAX_S)
    if not np.any(after):
        return None
    if np.all(np.isnan(s[after])):
        return None
    peak_t = t[after][np.nanargmax(s[after])]
    later = (t > peak_t) & (t <= peak_t + RECOVERY_CAP_S)
    below = np.nonzero(s[later] <= base + amp / 2)[0]
    return float(t[later][below[0]] - peak_t) if below.size else None


def gsr_events(t: np.ndarray, s: np.ndarray) -> list[tuple[float, float, float, float | None]]:
    """(onset_s, z, amp, recovery_s) for local maxima of z above threshold, >= EVENT_MIN_GAP_S apart."""
    steps, amps, z = gsr_scores(t, s)
    order = [i for i in np.argsort(-np.nan_to_num(z, nan=-np.inf)) if not np.isnan(z[i]) and z[i] >= GSR_Z_THRESHOLD]
    chosen: list[int] = []
    for i in order:
        if all(abs(steps[i] - steps[j]) >= EVENT_MIN_GAP_S for j in chosen):
            chosen.append(i)
    return sorted((float(steps[i]), float(z[i]), float(amps[i]), _recovery(t, s, steps[i], amps[i])) for i in chosen)


# ---------- PPG -> pulse rate ---------------------------------------------------
PEAK_WINDOW_S = 2.0  # longer than one beat at HR_MIN_BPM... enough to contain a systolic peak
PEAK_REL_HEIGHT = 0.6


def _rolling_max(y: np.ndarray, n: int) -> np.ndarray:
    if n <= 1 or len(y) < n:
        return np.full(y.shape, y.max() if y.size else 0.0)
    half = n // 2
    padded = np.pad(y, (half, n - half - 1), mode="edge")
    return np.lib.stride_tricks.sliding_window_view(padded, n).max(axis=1)


def pulse_rate(ppg: dict, hz: float = 50.0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (t_1hz, bpm_1hz, valid_mask_at_ppg_rate_times) from raw IR."""
    t, ir = _grid(ppg["t"], ppg["ir"], hz)
    if t.size < hz * 5:
        return np.array([]), np.array([]), np.array([])
    contact = np.nan_to_num(ir, nan=0) >= PPG_FINGER_OFF_IR
    x = np.nan_to_num(ir, nan=np.nanmedian(ir))
    y = _moving_average(x - _moving_average(x, int(hz)), max(1, int(hz * 0.1)))
    min_dist = int(hz * 60 / HR_MAX_BPM)
    local_std = np.sqrt(_moving_average(y**2, int(hz * 5)))
    # The diastolic (dicrotic) bump follows each beat ~0.3 s later; at slow pulse rates it is
    # farther apart than min_dist, so also require each peak to be near the local systolic height.
    local_max = _rolling_max(y, int(hz * PEAK_WINDOW_S))
    is_peak = (y[1:-1] > y[:-2]) & (y[1:-1] >= y[2:]) & contact[1:-1]
    is_peak &= (y[1:-1] > 0.3 * local_std[1:-1]) & (y[1:-1] >= PEAK_REL_HEIGHT * local_max[1:-1])
    cand = np.nonzero(is_peak)[0] + 1
    peaks: list[int] = []
    for p in cand:
        if peaks and p - peaks[-1] < min_dist:
            if y[p] > y[peaks[-1]]:
                peaks[-1] = p
        else:
            peaks.append(p)
    if len(peaks) < 3:
        return np.array([]), np.array([]), contact
    beat_t = t[peaks]
    ibi = np.diff(beat_t)
    bpm = 60 / ibi
    mid = beat_t[1:]
    ok = (bpm >= HR_MIN_BPM) & (bpm <= HR_MAX_BPM)
    med = np.array([np.median(bpm[max(0, i - 2) : i + 3]) for i in range(len(bpm))])
    ok &= np.abs(bpm - med) <= 0.25 * med
    if ok.sum() < 3:
        return np.array([]), np.array([]), contact
    grid = np.arange(np.ceil(t[0]), t[-1], 1.0)
    hr = np.interp(grid, mid[ok], bpm[ok])
    idx = np.clip(np.searchsorted(mid[ok], grid), 1, ok.sum() - 1)
    hr[(mid[ok][idx] - mid[ok][idx - 1]) > 3.0] = np.nan
    return grid, hr, contact


def hr_change(grid: np.ndarray, hr: np.ndarray, onset: float) -> tuple[float | None, float | None]:
    pre = _window(grid, hr, onset - HR_PRE_S, onset)
    post = _window(grid, hr, onset + HR_POST_START_S, onset + HR_POST_END_S)
    if pre.size < 5 or post.size < 10:
        return None, None
    base = float(np.median(pre))
    delta = float(post.mean() - base)
    smooth = _moving_average(np.nan_to_num(hr, nan=base), 10)
    later = (grid >= onset + HR_POST_START_S) & (grid <= onset + RECOVERY_CAP_S)
    back = np.nonzero(smooth[later] <= base + 2.0)[0]
    recovery = float(grid[later][back[0]] - onset) if back.size and delta >= HR_SUSTAINED_BPM else None
    return delta, recovery


# ---------- per person -----------------------------------------------------------
@dataclass(frozen=True)
class PersonPhysiology:
    reactions: tuple[Reaction, ...]
    state: PersonState
    ignored_after_gap_ms: tuple[int, ...] = ()


def _ppg_poor(ppg_t: np.ndarray, ppg_ok: np.ndarray, onset: float) -> bool:
    valid = ppg_ok[(ppg_t >= onset - HR_PRE_S) & (ppg_t <= onset + HR_POST_END_S)]
    return valid.size == 0 or valid.mean() < PPG_MIN_VALID_FRACTION


def _without_recontact_eda(state: PersonState, t: np.ndarray, s: np.ndarray) -> PersonState:
    """EDA levels are compared only within one continuous wearing (gsr_quality.recontact_times)."""
    recontacts = recontact_times(t, s) if t.size else []
    kept = tuple(
        p for p in state.periods
        if p.signal != "eda" or not crosses_recontact(p.start_ms / 1000, p.end_ms / 1000, recontacts)
    )
    return replace(state, periods=kept)


def person_physiology(person: str, series: dict, rest_ms: tuple[int, int] | None = None) -> PersonPhysiology:
    t, s = gsr_signal(series["gsr"])
    grid, hr, _contact = pulse_rate(series["ppg"])
    rest_s = None if rest_ms is None else (rest_ms[0] / 1000, rest_ms[1] / 1000)
    state = _without_recontact_eda(person_state(person, t, s, grid, hr, rest_s), t, s)
    ppg_t = np.asarray(series["ppg"]["t"], dtype=float) / 1000
    ppg_ok = np.asarray(series["ppg"]["ir"], dtype=float) >= PPG_FINGER_OFF_IR
    out = []
    events = gsr_events(t, s)
    recontacts = recontact_times(t, s) if t.size else []
    ignored: list[int] = []
    for onset, z, amp, rec in events:
        if any(0 <= onset - r <= GSR_IGNORE_AFTER_GAP_S for r in recontacts):
            ignored.append(round(onset * 1000))
            continue
        poor = _ppg_poor(ppg_t, ppg_ok, onset)
        delta, hr_rec = (None, None) if poor or not grid.size else hr_change(grid, hr, onset)
        out.append(
            Reaction(
                person=person,
                t_ms=round(onset * 1000),
                gsr_z=z,
                gsr_amp=amp,
                gsr_recovery_s=rec,
                hr_delta_bpm=delta,
                hr_recovery_s=hr_rec,
                hr_sustained=None if delta is None else delta >= HR_SUSTAINED_BPM,
                quality=(("ppg_poor",) if poor else ())
                + (("gsr_settling",) if any(0 <= onset - r <= GSR_SETTLE_S for r in recontacts) else ()),
                hr_z=None if poor else mean_z(state.hr_t, state.hr_z, onset + HR_POST_START_S, onset + HR_POST_END_S),
            )
        )
    gsr_onsets = [e[0] for e in events]
    for period in state.periods:
        if period.signal != "hr":
            continue
        start = period.start_ms / 1000
        if any(start - HR_ONLY_LEAD_S - HR_ONLY_MERGE_S <= g <= start + HR_ONLY_MERGE_S for g in gsr_onsets):
            continue
        onset = max(0.0, start - HR_ONLY_LEAD_S)
        delta, hr_rec = hr_change(grid, hr, onset) if grid.size else (None, None)
        out.append(
            Reaction(
                person=person,
                t_ms=round(onset * 1000),
                gsr_z=None,
                gsr_amp=None,
                gsr_recovery_s=None,
                hr_delta_bpm=delta,
                hr_recovery_s=hr_rec,
                hr_sustained=None if delta is None else delta >= HR_SUSTAINED_BPM,
                quality=(),
                hr_z=period.peak_z,
                source="hr",
            )
        )
    return PersonPhysiology(tuple(sorted(out, key=lambda r: r.t_ms)), state, tuple(ignored))


def person_reactions(person: str, series: dict) -> list[Reaction]:
    return list(person_physiology(person, series).reactions)


def coverage(series: dict) -> dict:
    """How much usable signal exists, so 'no reaction' is never confused with 'no data'."""
    gsr_n, ppg = len(series["gsr"]["t"]), series["ppg"]
    contact = np.asarray(ppg["ir"], dtype=float) >= PPG_FINGER_OFF_IR if ppg["ir"] else np.array([])
    _, adc = _grid(series["gsr"]["t"], series["gsr"]["adc"], GSR_HZ)
    graded = adc[~np.isnan(adc)] if adc.size else adc
    off = gsr_unusable(graded) if graded.size else graded
    return {
        "gsr_samples": gsr_n,
        "gsr_unusable_ratio": None if graded.size == 0 else round(float(off.mean()), 3),
        "ppg_samples": len(ppg["t"]),
        "ppg_contact_ratio": None if contact.size == 0 else round(float(contact.mean()), 3),
        "usable": gsr_n >= GSR_HZ * 30,
    }
