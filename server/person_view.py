"""What one participant may see of a session: their own body data and their own answers, never the other's.

Shared: the conversation itself (transcript, audio), since both took part in it.
Own only: sensor waveforms, reactions, "usual" levels, raised periods, self-reports, feedback, sent reports.
Hidden even indirectly:
- rows where this person is the SPEAKER: their category / priority / reactions / notes come from the
  other person's body, so only the text (and nothing derived from the listener) is shown;
- the "simultaneous" flag on own reactions (it says the other person reacted at the same time);
  "ask_external" is shown as "ask" for the same reason;
AI levels are shown for every utterance, one's own included (2026-11-11): the speaker also gets
feedback on their own words. For one's own utterances only the AI's reading of the text is shown;
the priority and category of that row come from the listener's body, so they stay hidden.
"""

from __future__ import annotations

from .schemas import DEVICE_IDS

OWN_SELF_REPORT_PREFIXES = ("seg:",)


def other(person: str) -> str:
    return next(d for d in DEVICE_IDS if d != person)


def _own_reaction(r: dict) -> dict:
    return {k: v for k, v in r.items() if k != "simultaneous"}


def _row_for(row: dict, person: str) -> dict:
    if row.get("listener") != person:
        return {"segment_id": row["segment_id"], "speaker": row.get("speaker"), "listener": row.get("listener")}
    category = "ask" if row.get("category") == "ask_external" else row.get("category")
    return {
        **row,
        "category": category,
        "reactions": [_own_reaction(r) for r in row.get("reactions", []) if r.get("person") == person],
    }


def candidates_for(cands: dict | None, person: str) -> dict | None:
    if not cands:
        return None
    return {
        "candidate_level": cands.get("candidate_level"),
        "ai_available": cands.get("ai_available"),
        "coverage": {person: (cands.get("coverage") or {}).get(person)},
        "profiles": {k: v for k, v in (cands.get("profiles") or {}).items() if k == person},
        "periods": [p for p in cands.get("periods", []) if p.get("person") == person],
        "rows": [_row_for(r, person) for r in cands.get("rows", [])],
        "unlinked_reactions": [_own_reaction(r) for r in cands.get("unlinked_reactions", []) if r.get("person") == person],
        "gaps": {k: v for k, v in (cands.get("gaps") or {}).items() if k == person},
        "hr_series": {k: v for k, v in (cands.get("hr_series") or {}).items() if k == person},
        "body_summary": {k: v for k, v in (cands.get("body_summary") or {}).items() if k == person},
    }


def analysis_for(analysis: dict | None) -> dict | None:
    """The AI reads only the words, not anyone's body, so both people see all of it."""
    return analysis


def self_report_for(reports: dict | None, person: str) -> dict:
    own_rx = f"rx:{person}:"
    return {
        k: v for k, v in (reports or {}).items()
        if v.get("by") == person and (k.startswith(OWN_SELF_REPORT_PREFIXES) or k.startswith(own_rx))
    }


def manifest_for(manifest: dict, person: str) -> dict:
    devices = manifest.get("devices") or {}
    return {**manifest, "devices": {k: v for k, v in devices.items() if k == person}}


def person_view(data: dict, person: str) -> dict:
    """data: the full session documents (as the operator-side loader returns them).
    Before the one-button analysis has finished (server/release.py) no results are included."""
    released = bool(data.get("released"))
    return {
        "person": person,
        "released": released,
        "manifest": manifest_for(data["manifest"], person),
        "device": data["devices"].get(person),
        "transcript": data.get("transcript") if released else None,
        "analysis": analysis_for(data.get("analysis")) if released else None,
        "candidates": candidates_for(data.get("candidates"), person) if released else None,
        "self_report": self_report_for(data.get("self_report"), person),
        "feedback": (data.get("feedback") or {}).get(person),
        "consult_sent": [s for s in data.get("consult_sent") or [] if s.get("by") == person],
    }
