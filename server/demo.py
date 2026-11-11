"""Demo only: a fresh "just recorded" session, copied from an existing one.

Copies the raw recording (audio and both sensors) and nothing produced afterwards (transcript, AI,
reactions, answers, sent reports), so each demo starts right after recording and "まとめて解析" runs live.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .schemas import DEVICE_IDS
from .storage import SESSION_ID_RE, InvalidSessionId, open_existing, validate_session_id

RAW_FILES = ("audio.wav", *(f"sensor_{d}.jsonl" for d in DEVICE_IDS))
MANIFEST_KEEP = ("protocol_version", "start_unix_ms", "stop_unix_ms", "record_audio", "consent_confirmed",
                 "baseline", "audio", "devices")
DEMO_PREFIX = "demo-"


class DemoCopy(BaseModel):
    source: str = Field(pattern=SESSION_ID_RE.pattern)


def new_demo_id(now_s: float, exists) -> str:
    base = DEMO_PREFIX + time.strftime("%Y%m%d-%H%M%S", time.localtime(now_s))
    sid, n = base, 1
    while exists(sid):
        n += 1
        sid = f"{base}-{n}"
    return validate_session_id(sid)


def fresh_copy(data_dir: Path, source_id: str, now_s: float | None = None) -> str:
    src = open_existing(data_dir, source_id)
    if not (src.dir / "audio.wav").exists():
        raise ValueError("source session has no audio")
    manifest = src.read_json("manifest.json") or {}
    if manifest.get("stop_unix_ms") is None:
        raise ValueError("source session is still recording or did not stop cleanly")
    sid = new_demo_id(time.time() if now_s is None else now_s, lambda s: (data_dir / s).exists())
    target = data_dir / sid
    target.mkdir(parents=True, exist_ok=False)
    for name in RAW_FILES:
        if (src.dir / name).exists():
            shutil.copy2(src.dir / name, target / name)
    copy = {k: manifest[k] for k in MANIFEST_KEEP if k in manifest}
    copy = {**copy, "session_id": sid, "note": f"demo copy of {source_id}", "demo_source": source_id}
    (target / "manifest.json").write_text(json.dumps(copy, ensure_ascii=False, indent=2), encoding="utf-8")
    return sid


def demo_router(data_dir: Path, is_recording) -> APIRouter:
    r = APIRouter(prefix="/api/demo")

    @r.post("/sessions")
    def create(body: DemoCopy) -> dict:
        if is_recording():
            raise HTTPException(409, "stop the running session first")
        try:
            return {"session_id": fresh_copy(data_dir, body.source)}
        except (InvalidSessionId, FileNotFoundError) as exc:
            raise HTTPException(404, "source session not found") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    return r
