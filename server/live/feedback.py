"""Live LED rules (PROJECT_SPEC §7.5).

Each person has up to three signs: their own button, the conversation's voice, and their body.
The signs of one person light the LEDs in front of the OTHER person. The count means "how many
signs overlap", not how unpleasant something was, so the signs are never weighted and callers
outside this package only ever see the count.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from ..schemas import DEVICE_IDS

MAX_LEDS = 3
# UNVERIFIED defaults; tune with mock 1on1s.
LED_HOLD_MS = 10_000
BODY_COOLDOWN_MS = 30_000  # keeps "the LED itself made me tense" out of the body sign


def _per_person(value):
    return {p: value for p in DEVICE_IDS}


def _other(person: str) -> str:
    return DEVICE_IDS[1 - DEVICE_IDS.index(person)]


def _check(person: str) -> None:
    if person not in DEVICE_IDS:
        raise ValueError(f"unknown person {person!r}")


@dataclass(frozen=True)
class LiveFeedback:
    body_opt_in: Mapping[str, bool]
    button_until: Mapping[str, int]
    body_until: Mapping[str, int]
    voice_until: int = 0

    @classmethod
    def start(cls, opted_in: Iterable[str] = ()) -> LiveFeedback:
        chosen = set(opted_in)
        return cls({p: p in chosen for p in DEVICE_IDS}, _per_person(0), _per_person(0))

    def press_button(self, person: str, now_ms: int) -> LiveFeedback:
        _check(person)
        return replace(self, button_until={**self.button_until, person: now_ms + LED_HOLD_MS})

    def voice_signal(self, now_ms: int) -> LiveFeedback:
        """Nobody knows who is speaking live, so a loud voice counts for both directions."""
        return replace(self, voice_until=now_ms + LED_HOLD_MS)

    def body_signal(self, person: str, now_ms: int) -> tuple[LiveFeedback, bool]:
        """Returns the new state and whether the sign was accepted."""
        _check(person)
        if not self.body_opt_in[person] or self._body_blocked(person, now_ms):
            return self, False
        return replace(self, body_until={**self.body_until, person: now_ms + LED_HOLD_MS}), True

    def _body_blocked(self, person: str, now_ms: int) -> bool:
        """Blocked just after this person's own body sign, or after seeing the other's sign."""
        other = _other(person)
        last = max(self.body_until[person], self.button_until[other], self.body_until[other])
        return last > 0 and now_ms < last + BODY_COOLDOWN_MS

    def set_body_opt_in(self, person: str, enabled: bool) -> LiveFeedback:
        _check(person)
        return replace(self, body_opt_in={**self.body_opt_in, person: enabled})

    def led_counts(self, now_ms: int) -> dict[str, int]:
        """LEDs lit in front of each person: the number of the other person's active signs."""
        return {p: self._active_signs(_other(p), now_ms) for p in DEVICE_IDS}

    def _active_signs(self, person: str, now_ms: int) -> int:
        body_until = self.body_until[person] if self.body_opt_in[person] else 0
        limits = (self.button_until[person], body_until, self.voice_until)
        return sum(now_ms < limit for limit in limits)
