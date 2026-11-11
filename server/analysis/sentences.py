"""Cut the transcript into sentences, keeping Whisper's word times, so the AI can say who said each one.

Local speaker separation can merge two voices into one long utterance (2026-11-11: an 18 s line held
both sides). Sentences are short enough that each is almost always one person, and every sentence
keeps exact times from the words, so linking to body reactions stays as precise as before.
"""

from __future__ import annotations

SENTENCE_END = ("。", "？", "！", "?", "!", "…")
PAUSE_SPLIT_MS = 700  # a pause this long also ends a sentence
MAX_CHARS = 60  # very long runs without punctuation are cut at the next pause-free word boundary


def split_sentences(words: list[list]) -> list[dict]:
    """words: [[start_ms, end_ms, text], ...] in time order -> [{start_ms, end_ms, text}, ...]."""
    out: list[dict] = []
    current: list[list] = []

    def flush() -> None:
        text = "".join(w[2] for w in current).strip()
        if text:
            out.append({"start_ms": current[0][0], "end_ms": current[-1][1], "text": text})
        current.clear()

    for w in words:
        if current and (w[0] - current[-1][1] >= PAUSE_SPLIT_MS or len("".join(x[2] for x in current)) >= MAX_CHARS):
            flush()
        current.append(w)
        if str(w[2]).strip().endswith(SENTENCE_END):
            flush()
    if current:
        flush()
    return out


def guess_speaker(sentence: dict, segments: list[dict]) -> str | None:
    """The local separation's guess: the speaker of the utterance overlapping this sentence most."""
    best, best_overlap = None, 0
    for s in segments:
        ov = min(sentence["end_ms"], s["end_ms"]) - max(sentence["start_ms"], s["start_ms"])
        if ov > best_overlap and s.get("speaker"):
            best, best_overlap = s["speaker"], ov
    return best
