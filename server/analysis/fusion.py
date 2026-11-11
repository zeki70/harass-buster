"""Combine the AI level of each utterance with the LISTENER's physiological reaction (PROJECT_SPEC §7.3).

Physiology never changes the AI level. It may only ADD weight, never remove it (decided 2026-10-29):
- level >= CANDIDATE_LEVEL with a listener reaction -> "priority"
- level == PROMOTE_LEVEL (1) with a listener reaction -> promoted to "priority" as well, shown as
  "振り返り優先" (never as "possible harassment")
- no reaction never lowers a level or removes a candidate
- display_level = AI level + 1 (max 3) when ONLY the listener reacted at that utterance
  (not simultaneous with the speaker). It is a presentation priority shown next to the AI level,
  never written back as the AI level. Utterances inside an already-continuing elevated stretch
  get a note, not +1, so one remark does not raise everything after it.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right

from .baseline import PersonState
from .classifier import CANDIDATE_LEVEL
from .physiology import Reaction

PROMOTE_LEVEL = CANDIDATE_LEVEL - 1  # level 1 + listener reaction -> reflection priority
MAX_LEVEL = 3
LINK_AFTER_END_MS = 5000  # onset may come up to this long after the utterance ends
LINK_AFTER_END_MS_HR = 10000  # pulse-only onsets are estimated, so allow a wider window
SIMULTANEOUS_MS = 3000  # A and B reacting this close together -> likely a shared external cause
CONTEXT_LOOKBACK_MS = 15000
MEASURED_MIN_FRACTION = 0.5  # below this share of usable GSR during an utterance, "no reaction" means nothing

CATEGORY_LABELS = {
    "priority": "振り返り優先（発言の段階が高い、または段階1で聞き手に反応あり）",
    "audio_only": "発言由来の候補（聞き手の反応は検出されず）",
    "ask": "本人に確認（反応はあるが、発言の段階は低い）",
    "ask_external": "両者が同時に反応（外部要因の可能性）",
}


def _other(speaker: str | None) -> str | None:
    return {"A": "B", "B": "A"}.get(speaker or "")


def mark_simultaneous(reactions: dict[str, list[Reaction]]) -> set[tuple[str, int]]:
    a, b = reactions.get("A", []), reactions.get("B", [])
    both = set()
    for ra in a:
        for rb in b:
            if abs(ra.t_ms - rb.t_ms) <= SIMULTANEOUS_MS:
                both |= {("A", ra.t_ms), ("B", rb.t_ms)}
    return both


def _speaking(person: str, t_ms: int, segments: list[dict]) -> bool:
    return any(s.get("speaker") == person and s["start_ms"] <= t_ms <= s["end_ms"] for s in segments)


def link(reaction: Reaction, segments: list[dict]) -> dict | None:
    """Latest utterance by someone ELSE whose window [start, end+5 s] contains the onset."""
    after = LINK_AFTER_END_MS_HR if reaction.source == "hr" else LINK_AFTER_END_MS
    hits = [
        s
        for s in segments
        if s.get("speaker") and s["speaker"] != reaction.person
        and s["start_ms"] <= reaction.t_ms <= s["end_ms"] + after
    ]
    return max(hits, key=lambda s: s["start_ms"]) if hits else None


SIGNAL_NAMES = {"hr": "脈", "eda": "皮膚の電気反応（EDA）"}


def _period_notes(person: str | None, seg: dict, states: dict[str, PersonState]) -> list[str]:
    if person is None or person not in states:
        return []
    return [
        f"この時間帯、{person}の{SIGNAL_NAMES[p.signal]}は普段（会話全体の中央値）より高い状態だった（最大 z={p.peak_z:.1f}）"
        for p in states[person].periods
        if p.start_ms <= seg["end_ms"] + LINK_AFTER_END_MS and p.end_ms >= seg["start_ms"]
    ]


def measured_fraction(times_ms: list[int] | None, hz: float, start_ms: int, end_ms: int) -> float | None:
    """Share of the expected usable GSR samples that exist in [start, end]. None = no data source."""
    if times_ms is None:
        return None
    expected = max(1.0, (end_ms - start_ms) / 1000 * hz)
    lo, hi = bisect_left(times_ms, start_ms), bisect_right(times_ms, end_ms)
    return min(1.0, (hi - lo) / expected)


def fuse(
    segments: list[dict],
    analysis: dict | None,
    reactions: dict[str, list[Reaction]],
    coverage: dict,
    states: dict[str, PersonState] | None = None,
    measured: dict[str, list[int]] | None = None,
    measured_hz: float = 10.0,
) -> dict:
    """measured: per person, the session times (ms, sorted) of usable GSR samples."""
    states = states or {}
    measured = measured or {}
    levels = {i["segment_id"]: i["level"] for i in (analysis or {}).get("items", [])}
    simultaneous = mark_simultaneous(reactions)
    by_segment: dict[int, list[dict]] = {}
    unlinked = []
    for person, items in reactions.items():
        for r in items:
            info = {
                **r.to_dict(),
                "simultaneous": (person, r.t_ms) in simultaneous,
                "while_speaking": _speaking(person, r.t_ms, segments),
            }
            seg = link(r, segments)
            if seg is None:
                prev = [s for s in segments if 0 <= r.t_ms - s["start_ms"] <= CONTEXT_LOOKBACK_MS]
                info["context_segment_id"] = max(prev, key=lambda s: s["start_ms"])["id"] if prev else None
                unlinked.append(info)
            else:
                by_segment.setdefault(seg["id"], []).append(info)

    rows = []
    for s in segments:
        level = levels.get(s["id"])
        listener = _other(s.get("speaker"))
        listener_rx = [r for r in by_segment.get(s["id"], []) if r["person"] == listener]
        genuine = [r for r in listener_rx if not r["simultaneous"]]
        high = level is not None and level >= CANDIDATE_LEVEL
        promoted = bool(genuine) and level == PROMOTE_LEVEL
        display_level = None if level is None else min(MAX_LEVEL, level + 1) if genuine else level
        listener_cov = coverage.get(listener or "", {})
        frac = None if listener is None else measured_fraction(
            measured.get(listener), measured_hz, s["start_ms"], s["end_ms"] + LINK_AFTER_END_MS
        )
        unmeasured = frac is not None and frac < MEASURED_MIN_FRACTION and not listener_rx
        if (high and genuine) or promoted:
            category = "priority"
        elif high:
            category = "audio_only"
        elif genuine:
            category = "ask"
        elif listener_rx:
            category = "ask_external"
        else:
            category = None
        notes = []
        if promoted:
            notes.append("発言の段階は1（業務上の指導の範囲）だが、聞き手に反応があったため振り返り優先にした。ハラスメントの可能性を示すものではない")
        if listener is None:
            notes.append("話者が未設定のため、聞き手の反応は対応付けていない")
        elif category == "audio_only" and not listener_cov.get("usable"):
            notes.append(f"{listener}の生体データが不足しており、反応の有無は分からない")
        elif unmeasured:
            notes.append(f"この発言の間、{listener}のセンサーの値がほとんど取れていない（反応の有無は分からない）")
        notes.extend(_period_notes(listener, s, states))
        if any(r["while_speaking"] for r in listener_rx):
            notes.append("反応の時点で聞き手自身も話していた（発話自体で上がることがある）")
        rows.append(
            {
                "segment_id": s["id"],
                "speaker": s.get("speaker"),
                "listener": listener,
                "level": level,
                "category": category,
                "promoted_by_reaction": promoted,
                "listener_measured": None if frac is None else not unmeasured,
                "display_level": display_level,
                "reactions": by_segment.get(s["id"], []),
                "notes": notes,
            }
        )
    audio_set = [r["segment_id"] for r in rows if r["level"] is not None and r["level"] >= CANDIDATE_LEVEL]
    phys_set = [
        r["segment_id"]
        for r in rows
        if any(not x["simultaneous"] for x in r["reactions"] if x["person"] == r["listener"])
    ]
    review_set = [r["segment_id"] for r in rows if r["category"] in ("priority", "audio_only")]
    return {
        "candidate_level": CANDIDATE_LEVEL,
        "ai_available": analysis is not None,
        "coverage": coverage,
        "profiles": {p: st.profile.to_dict() for p, st in states.items()},
        "periods": [pd.to_dict() for st in states.values() for pd in st.periods],
        "rows": rows,
        "unlinked_reactions": unlinked,
        # for experiment 1 (audio only / physiology only / combined)
        "sets": {
            "audio": audio_set,
            "physiology": phys_set,
            "combined": sorted(set(audio_set) | set(phys_set)),
        },
        # what the product actually shows as candidates (level>=2, plus level 1 promoted by a reaction)
        "review_candidates": review_set,
    }
