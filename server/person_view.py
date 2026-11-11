"""What one participant may see of a session: their own body data and their own answers, never the other's.

Shared: the conversation itself (transcript, audio), since both took part in it.
Own only: sensor waveforms, reactions, "usual" levels, raised periods, self-reports, feedback, sent reports.
Hidden even indirectly:
- rows where this person is the SPEAKER: their category / priority / reactions / notes come from the
  other person's body, so only the text (and nothing derived from the listener) is shown;
- the "simultaneous" flag on own reactions (it says the other person reacted at the same time);
  "ask_external" is shown as "ask" for the same reason;
- AI levels for one's own utterances (the AI rates the speaker's words as a reflection prompt for the
  listener; showing them to the speaker would turn it into a verdict on that person).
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
    }


def analysis_for(analysis: dict | None, transcript: dict | None, person: str) -> dict | None:
    """AI items only for utterances this person heard (spoken by the other)."""
    if not analysis:
        return None
    speakers = {s["id"]: s.get("speaker") for s in (transcript or {}).get("segments", [])}
    heard = {i for i, sp in speakers.items() if sp == other(person)}
    return {
        **{k: v for k, v in analysis.items() if k not in ("items", "candidates")},
        "items": [i for i in analysis.get("items", []) if i.get("segment_id") in heard],
        "candidates": [c for c in analysis.get("candidates", []) if c in heard],
    }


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
    """data: the full session documents (as the operator-side loader returns them)."""
    return {
        "person": person,
        "manifest": manifest_for(data["manifest"], person),
        "device": data["devices"].get(person),
        "transcript": data.get("transcript"),
        "analysis": analysis_for(data.get("analysis"), data.get("transcript"), person),
        "candidates": candidates_for(data.get("candidates"), person),
        "self_report": self_report_for(data.get("self_report"), person),
        "feedback": (data.get("feedback") or {}).get(person),
        "consult_sent": [s for s in data.get("consult_sent") or [] if s.get("by") == person],
    }
