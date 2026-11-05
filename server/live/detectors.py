"""Cheap online detectors for the live LED. The session-level analysis stays in server/analysis.

Both compare a person (or the room) with their own recent past, because the raw values are
uncalibrated. All thresholds are UNVERIFIED on real hardware and real voices.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np

from ..analysis.physiology import GSR_AROUSAL_SIGN, GSR_Z_THRESHOLD
from ..analysis.prosody import LOUD_DB_ABOVE_OWN_MEDIAN, SILENCE_DBFS
from ..stats import GSR_SATURATION_HIGH, GSR_SATURATION_LOW

GSR_WINDOW_SAMPLES = 600  # 60 s at 10 Hz
GSR_WARMUP_SAMPLES = 300
GSR_RECENT_SAMPLES = 10  # 1 s being judged
GSR_LAG_SAMPLES = 30  # compared with the level 3-5 s earlier, so slow drift and old reactions drop out
GSR_PRIOR_SAMPLES = 20
GSR_MIN_SCALE = 3.0  # ADC counts; stops a very flat signal from turning noise into huge z

LEVEL_STEP_MS = 100
LEVEL_WINDOW = 600  # 60 s of speech
LEVEL_WARMUP = 50  # 5 s of speech
LEVEL_RECENT = 5  # 0.5 s, so a cough or a dropped pen does not count
INT16_FULL_SCALE = 32768.0
SILENT_DBFS = -120.0


def block_dbfs(chunk: bytes) -> float:
    """RMS level of a little-endian int16 audio block."""
    samples = np.frombuffer(chunk, dtype="<i2").astype(np.float64)
    if samples.size == 0:
        return SILENT_DBFS
    rms = math.sqrt(float(np.mean(samples**2))) / INT16_FULL_SCALE
    return 20 * math.log10(rms) if rms > 0 else SILENT_DBFS


@dataclass(frozen=True)
class GsrDetector:
    samples: tuple[int, ...] = ()
    above: bool = False

    def observe(self, adc: int) -> tuple[GsrDetector, bool]:
        """Fires once when the last second moves quickly in the arousal direction."""
        if adc <= GSR_SATURATION_LOW or adc >= GSR_SATURATION_HIGH:
            return GsrDetector(), False  # off the skin: the baseline no longer means anything
        samples = (*self.samples, adc)[-GSR_WINDOW_SAMPLES:]
        if len(samples) < GSR_WARMUP_SAMPLES:
            return replace(self, samples=samples), False
        above = self._z(samples) >= GSR_Z_THRESHOLD
        return replace(self, samples=samples, above=above), above and not self.above

    @staticmethod
    def _z(samples: tuple[int, ...]) -> float:
        """Recent change against how much this person's signal usually moves over the same lag."""
        values = np.asarray(samples, dtype=float)
        changes = values[GSR_LAG_SAMPLES:] - values[:-GSR_LAG_SAMPLES]
        spread = float(np.median(np.abs(changes - np.median(changes))))
        scale = max(1.4826 * spread, GSR_MIN_SCALE)
        recent = float(np.mean(values[-GSR_RECENT_SAMPLES:]))
        prior = float(np.median(values[-GSR_LAG_SAMPLES - GSR_PRIOR_SAMPLES : -GSR_LAG_SAMPLES]))
        return GSR_AROUSAL_SIGN * (recent - prior) / scale


@dataclass(frozen=True)
class LoudnessDetector:
    levels: tuple[float, ...] = ()
    last_ms: int | None = None
    above: bool = False

    def observe(self, t_ms: int, dbfs: float) -> tuple[LoudnessDetector, bool]:
        """Fires once when speech stays well above the room's recent speech level."""
        if dbfs <= SILENCE_DBFS:
            return replace(self, above=False), False
        if self.last_ms is not None and t_ms - self.last_ms < LEVEL_STEP_MS:
            return self, False
        levels = (*self.levels, dbfs)[-LEVEL_WINDOW:]
        if len(levels) < LEVEL_WARMUP:
            return replace(self, levels=levels, last_ms=t_ms), False
        baseline = float(np.median(levels[:-LEVEL_RECENT]))
        recent = float(np.mean(levels[-LEVEL_RECENT:]))
        above = recent - baseline >= LOUD_DB_ABOVE_OWN_MEDIAN
        return replace(self, levels=levels, last_ms=t_ms, above=above), above and not self.above
