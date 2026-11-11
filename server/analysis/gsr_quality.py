"""GSR samples that are not skin signal: the off-skin ceiling, and jumps too fast to be sweat.

Found in the 2026-11-05 recording (s20261105-140609): about 13% of GSR samples sat at 927-931
(the session maximum, noise of +-2 counts) while the worn signal was around 800-850. Coming back
from that ceiling is a drop in ADC, which the reaction detector reads as arousal.

UNVERIFIED: that the ceiling means "fingers off" is inferred from the data. Confirm by lifting the
fingers off the electrodes on the real device and reading the value (docs/TASKS.md Phase 1).
The rule is relative to the session (no fixed ADC value), because the level depends on wiring and
on the Pi-side conversion.

Jumps: while worn and still, consecutive samples (10 Hz) never differed by more than 10 counts.
While the fingers were being put back they jumped by up to 74 counts in 0.1 s. A skin response
takes about a second to rise, so jumps faster than MAX_RATE_COUNTS_PER_S are treated as contact
changes. UNVERIFIED threshold, from one recording of one person.
"""

from __future__ import annotations

import numpy as np

OFF_MARGIN = 4  # counts below the session maximum still counted as the ceiling
OFF_MIN_RUN_S = 2.0  # one run must last this long...
OFF_MIN_TOTAL_S = 5.0  # ...and all runs together this long, before the ceiling is treated as "off"
OFF_MIN_ABOVE_MEDIAN = 30  # the ceiling must stand clearly above the worn level
GUARD_BEFORE_S = 1.0
GUARD_AFTER_S = 3.0  # the reading settles for a few seconds after the fingers are back
MAX_RATE_COUNTS_PER_S = 200.0  # 20 counts between two 10 Hz samples
JUMP_GUARD_S = 2.0


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """[start, end) index pairs of consecutive True values."""
    if not mask.any():
        return []
    padded = np.concatenate([[False], mask, [False]])
    edges = np.flatnonzero(np.diff(padded.astype(np.int8)))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def gsr_off_mask(adc: np.ndarray, hz: float) -> np.ndarray:
    """True where the sample is the off-skin ceiling (or settling next to it). NaN input stays False."""
    valid = ~np.isnan(adc)
    off = np.zeros(adc.shape, dtype=bool)
    if valid.sum() < hz * OFF_MIN_TOTAL_S:
        return off
    top = float(np.nanmax(adc))
    if top - float(np.nanmedian(adc)) < OFF_MIN_ABOVE_MEDIAN:
        return off
    near = valid & (adc >= top - OFF_MARGIN)
    runs = _runs(near)
    lengths = [(b - a) / hz for a, b in runs]
    if not lengths or max(lengths) < OFF_MIN_RUN_S or sum(lengths) < OFF_MIN_TOTAL_S:
        return off
    before, after = round(GUARD_BEFORE_S * hz), round(GUARD_AFTER_S * hz)
    for a, b in runs:
        off[max(0, a - before) : min(adc.size, b + after)] = True
    return off


def gsr_jump_mask(adc: np.ndarray, hz: float) -> np.ndarray:
    """True within JUMP_GUARD_S of a sample-to-sample change faster than skin can produce."""
    off = np.zeros(adc.shape, dtype=bool)
    if adc.size < 2:
        return off
    with np.errstate(invalid="ignore"):
        jumps = np.flatnonzero(np.abs(np.diff(adc)) > MAX_RATE_COUNTS_PER_S / hz)
    guard = round(JUMP_GUARD_S * hz)
    for i in jumps.tolist():
        off[max(0, i - guard) : min(adc.size, i + 1 + guard)] = True
    return off


def nan_moving_average(x: np.ndarray, n: int) -> np.ndarray:
    """Centered mean over the valid samples only. All-NaN windows stay NaN (never filled in)."""
    if n <= 1 or len(x) < n:
        return x.copy()
    valid = ~np.isnan(x)
    k = np.ones(n)
    num = np.convolve(np.where(valid, x, 0.0), k, mode="same")
    den = np.convolve(valid.astype(float), k, mode="same")
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(den > 0, num / den, np.nan)


RECONTACT_GAP_S = 2.0  # a stretch of unusable GSR at least this long means the contact was redone
RECONTACT_SETTLE_S = 60.0


def recontact_times(t_s: np.ndarray, s: np.ndarray) -> list[float]:
    """Times (s) where usable GSR resumes after a gap. The EDA level before and after is not
    comparable: on 2026-11-05 the worn level moved from ~830 to ~764 after the fingers were put back."""
    gaps = _runs(np.isnan(s))
    return [float(t_s[b]) for a, b in gaps if b < t_s.size and t_s[b - 1] - t_s[a] >= RECONTACT_GAP_S - 1e-9]


def crosses_recontact(start_s: float, end_s: float, recontacts: list[float]) -> bool:
    """An EDA level period that starts within RECONTACT_SETTLE_S after a re-contact (or spans one)."""
    return any(start_s - RECONTACT_SETTLE_S <= r <= end_s for r in recontacts)
