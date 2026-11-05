"""Owns the live state of one session. Called from the event loop, API threads and the WAV writer."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable

from ..schemas import DEVICE_IDS
from .detectors import GsrDetector, LoudnessDetector
from .feedback import LiveFeedback

log = logging.getLogger(__name__)

STALE_SAMPLE_MS = 5000  # samples replayed after a reconnect must not light an LED now

SignalSink = Callable[[dict], None]


class LiveController:
    def __init__(self, opted_in: Iterable[str], sink: SignalSink) -> None:
        self._sink = sink
        self._lock = threading.Lock()
        self._feedback = LiveFeedback.start(opted_in)
        self._gsr = {d: GsrDetector() for d in DEVICE_IDS}
        self._boot: dict[str, str | None] = {d: None for d in DEVICE_IDS}
        self._loudness = LoudnessDetector()

    def press_button(self, person: str, now_ms: int) -> None:
        with self._lock:
            self._feedback = self._feedback.press_button(person, now_ms)
            self._record(person, "button", True, now_ms)

    def observe_sign(self, person: str, source: str, age_ms: int, now_ms: int) -> None:
        with self._lock:
            fresh = age_ms <= STALE_SAMPLE_MS
            if fresh:
                self._feedback = self._feedback.press_button(person, now_ms)
            self._record(person, "button", fresh, now_ms, source)

    def set_body_opt_in(self, person: str, enabled: bool, now_ms: int) -> None:
        with self._lock:
            self._feedback = self._feedback.set_body_opt_in(person, enabled)
            self._record(person, "body_opt_in" if enabled else "body_opt_out", True, now_ms)

    def observe_gsr(self, person: str, boot_id: str, adc: int, age_ms: int, now_ms: int) -> None:
        with self._lock:
            detector = self._gsr[person] if self._boot[person] == boot_id else GsrDetector()
            detector, fired = detector.observe(adc)
            self._gsr = {**self._gsr, person: detector}
            self._boot = {**self._boot, person: boot_id}
            if fired and age_ms <= STALE_SAMPLE_MS:
                self._feedback, accepted = self._feedback.body_signal(person, now_ms)
                self._record(person, "body", accepted, now_ms)

    def observe_level(self, dbfs: float, now_ms: int) -> None:
        with self._lock:
            self._loudness, fired = self._loudness.observe(now_ms, dbfs)
            if fired:
                self._feedback = self._feedback.voice_signal(now_ms)
                self._record(None, "voice", True, now_ms)

    def public_state(self, now_ms: int) -> dict:
        """What everyone may see: the count and the sharing choices, never which sign fired."""
        with self._lock:
            return {
                "led": self._feedback.led_counts(now_ms),
                "body_opt_in": dict(self._feedback.body_opt_in),
            }

    def _record(
        self, person: str | None, signal: str, accepted: bool, now_ms: int, source: str | None = None
    ) -> None:
        row = {
            "unix_ms": now_ms,
            "person": person,
            "signal": signal,
            "accepted": accepted,
            **({} if source is None else {"source": source}),
        }
        try:
            self._sink(row)
        except OSError:
            log.exception("could not save live signal %s", signal)
