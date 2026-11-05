"""Loudness per utterance, relative to the same speaker's typical level.

Single shared mic: absolute level depends on distance to the mic, so only the
within-speaker difference is meaningful (PROJECT_SPEC §7.2 applies the same idea to physiology).
"""

from __future__ import annotations

import numpy as np

SR = 16_000
FRAME_S = 0.05
SILENCE_DBFS = -55.0
LOUD_DB_ABOVE_OWN_MEDIAN = 6.0  # UNVERIFIED default; tune with real recordings


def frame_dbfs(audio: np.ndarray) -> np.ndarray:
    n = int(FRAME_S * SR)
    usable = len(audio) // n * n
    frames = audio[:usable].reshape(-1, n)
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    return 20 * np.log10(np.maximum(rms, 1e-9))


def utterance_level(db: np.ndarray, start_s: float, end_s: float) -> float | None:
    """90th percentile of voiced frames: robust to pauses inside the utterance."""
    a, b = int(start_s / FRAME_S), max(int(end_s / FRAME_S), int(start_s / FRAME_S) + 1)
    seg = db[a:b]
    voiced = seg[seg > SILENCE_DBFS]
    return None if voiced.size == 0 else float(np.percentile(voiced, 90))


def relative_loudness(levels: list[float | None], speakers: list[str | None]) -> list[float | None]:
    """dB above the median level of the same speaker (None speaker = everyone pooled)."""
    out: list[float | None] = []
    for lvl, spk in zip(levels, speakers):
        same = [v for v, s in zip(levels, speakers) if v is not None and s == spk]
        out.append(None if lvl is None or not same else round(lvl - float(np.median(same)), 1))
    return out
