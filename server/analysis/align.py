"""Combine word-level ASR with speaker turns into speaker-attributed utterances."""

from __future__ import annotations

from dataclasses import dataclass

PAUSE_SPLIT_S = 1.0  # same speaker, but a pause this long starts a new utterance


@dataclass(frozen=True)
class Word:
    start_s: float
    end_s: float
    text: str


@dataclass(frozen=True)
class Turn:
    start_s: float
    end_s: float
    speaker: int  # diarization cluster id, 0-based


@dataclass(frozen=True)
class Utterance:
    start_s: float
    end_s: float
    text: str
    cluster: int | None
    overlap: bool  # another speaker's turn overlaps this utterance


def speaker_of(word: Word, turns: list[Turn]) -> int | None:
    """Cluster whose turn overlaps the word most; nearest turn if none overlaps."""
    if not turns:
        return None
    best, best_overlap = None, 0.0
    for t in turns:
        ov = min(word.end_s, t.end_s) - max(word.start_s, t.start_s)
        if ov > best_overlap:
            best, best_overlap = t.speaker, ov
    if best is not None:
        return best
    mid = (word.start_s + word.end_s) / 2
    return min(turns, key=lambda t: min(abs(mid - t.start_s), abs(mid - t.end_s))).speaker


def _overlaps_other(start: float, end: float, cluster: int | None, turns: list[Turn]) -> bool:
    return any(
        t.speaker != cluster and min(end, t.end_s) - max(start, t.start_s) > 0.2 for t in turns
    )


def build_utterances(words: list[Word], turns: list[Turn]) -> list[Utterance]:
    groups: list[tuple[int | None, list[Word]]] = []
    for w in words:
        spk = speaker_of(w, turns)
        if groups and groups[-1][0] == spk and w.start_s - groups[-1][1][-1].end_s < PAUSE_SPLIT_S:
            groups[-1][1].append(w)
        else:
            groups.append((spk, [w]))
    out = []
    for spk, ws in groups:
        text = "".join(w.text for w in ws).strip()
        if not text:
            continue
        start, end = ws[0].start_s, ws[-1].end_s
        out.append(Utterance(start, end, text, spk, _overlaps_other(start, end, spk, turns)))
    return out


def cluster_to_label(utterances: list[Utterance]) -> dict[int, str]:
    """First cluster to speak becomes 'A'. The user can swap this in the UI."""
    order: list[int] = []
    for u in utterances:
        if u.cluster is not None and u.cluster not in order:
            order.append(u.cluster)
    labels = "AB"
    return {c: labels[i] if i < len(labels) else f"S{i + 1}" for i, c in enumerate(order)}
