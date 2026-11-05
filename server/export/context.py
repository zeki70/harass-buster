"""Which part of the conversation goes with a chosen scene.

v1: a fixed window (2 minutes before and after), widened so no utterance is cut in half.
Planned: a selector that follows the topic (where the exchange about this matter starts and
ends), e.g. from embeddings or an LLM. Anything implementing ContextSelector can replace it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

DEFAULT_CONTEXT_MS = 120_000
MAX_CONTEXT_MS = 600_000


@dataclass(frozen=True)
class Anchor:
    start_ms: int
    end_ms: int
    key: str  # "seg:<id>" or "rx:<person>:<ms>"


@dataclass(frozen=True)
class Range:
    start_ms: int
    end_ms: int
    anchors: tuple[str, ...]


class ContextSelector(Protocol):
    name: str

    def select(self, anchors: list[Anchor], segments: list[dict], duration_ms: int) -> list[Range]: ...


class FixedWindowSelector:
    def __init__(self, context_ms: int = DEFAULT_CONTEXT_MS) -> None:
        if not 0 <= context_ms <= MAX_CONTEXT_MS:
            raise ValueError(f"context_ms must be 0..{MAX_CONTEXT_MS}")
        self.context_ms = context_ms
        self.name = f"fixed-window:±{context_ms // 1000}s"

    def select(self, anchors: list[Anchor], segments: list[dict], duration_ms: int) -> list[Range]:
        raw = sorted(
            (
                max(0, a.start_ms - self.context_ms),
                min(duration_ms, a.end_ms + self.context_ms),
                a.key,
            )
            for a in anchors
        )
        widened = [(*_snap(start, end, segments), key) for start, end, key in raw]
        return _merge(widened)


def _snap(start: int, end: int, segments: list[dict]) -> tuple[int, int]:
    """Extend the range so utterances crossing its edges are included whole."""
    for s in segments:
        if s["start_ms"] < start < s["end_ms"]:
            start = s["start_ms"]
        if s["start_ms"] < end < s["end_ms"]:
            end = s["end_ms"]
    return start, end


def _merge(ranges: list[tuple[int, int, str]]) -> list[Range]:
    out: list[Range] = []
    for start, end, key in sorted(ranges):
        if out and start <= out[-1].end_ms:
            last = out[-1]
            out[-1] = Range(last.start_ms, max(last.end_ms, end), (*last.anchors, key))
        else:
            out.append(Range(start, end, (key,)))
    return out
