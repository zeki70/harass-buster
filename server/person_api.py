"""Routes for one participant's own screen (web/me.html). Every route needs that person's token.

The person is fixed by the URL and the token, so nobody can answer or send in the other person's name.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .consult import ConsultBody, ConsultService, FeedbackBody, SendBody
from .export.context import DEFAULT_CONTEXT_MS, MAX_CONTEXT_MS, FixedWindowSelector
from .export.report import ExportError, ExportRequest, build_report
from .person_auth import PersonAuth
from .person_view import person_view
from .release import is_released
from .storage import SessionStore

SELF_REPORT_KEY_RE = re.compile(r"^(seg:\d{1,6}|rx:[AB]:\d{1,9})$")
MAX_NOTE_CHARS = 500


class SelfReport(BaseModel):
    answer: Literal["discomfort", "no_discomfort", "unsure"] | None
    note: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)


class ExportBody(BaseModel):
    scenes: list[str] = Field(min_length=1, max_length=100)
    include_audio: bool = False
    include_ai: bool = False
    context_ms: int = Field(default=DEFAULT_CONTEXT_MS, ge=0, le=MAX_CONTEXT_MS)


def check_scene_keys(keys: list[str], person: str) -> None:
    if any(not SELF_REPORT_KEY_RE.fullmatch(k) for k in keys):
        raise HTTPException(422, "scenes must be seg:<id> or rx:<A|B>:<ms>")
    if any(k.startswith("rx:") and not k.startswith(f"rx:{person}:") for k in keys):
        raise HTTPException(403, "他の参加者の生体反応は扱えません")


def scenes_need_release(store: SessionStore, scenes: list[str]) -> None:
    """Scenes quote the transcript, which stays hidden until the one-button analysis (server/release.py)."""
    if scenes and not is_released(store):
        raise HTTPException(409, "まとめて解析が終わるまで、場面は選べません")


def updated_self_report(current: dict, key: str, person: str, body: SelfReport, now_ms: int) -> dict:
    if body.answer is None:
        return {k: v for k, v in current.items() if k != key}
    entry = {"answer": body.answer, "by": person, "updated_unix_ms": now_ms}
    if body.note and body.note.strip():
        entry = {**entry, "note": body.note.strip()}
    return {**current, key: entry}


class PersonService:
    def __init__(
        self,
        auth: PersonAuth,
        store_or_404: Callable[[str], SessionStore],
        load_session: Callable[[SessionStore], dict],
        list_sessions: Callable[[], list[dict]],
        consult: ConsultService,
    ) -> None:
        self._auth = auth
        self._store = store_or_404
        self._load = load_session
        self._list = list_sessions
        self._consult = consult

    def router(self) -> APIRouter:
        r = APIRouter(prefix="/api/me/{person}")
        auth = self._auth

        @r.get("/check")
        def check(person: str, x_person_token: str | None = Header(default=None)) -> dict:
            auth.check(person, x_person_token)
            return {"person": person, "desk_available": self._consult.desk_available}

        @r.get("/sessions")
        def sessions(person: str, x_person_token: str | None = Header(default=None)) -> list[dict]:
            auth.check(person, x_person_token)
            return [
                {"session_id": m["session_id"], "start_unix_ms": m.get("start_unix_ms"),
                 "stop_unix_ms": m.get("stop_unix_ms")}
                for m in self._list()
            ]

        @r.get("/sessions/{session_id}/timeline")
        def timeline(person: str, session_id: str, x_person_token: str | None = Header(default=None)) -> dict:
            auth.check(person, x_person_token)
            return person_view(self._load(self._store(session_id)), person)

        @r.put("/sessions/{session_id}/self-report/{key}")
        def self_report(
            person: str, session_id: str, key: str, body: SelfReport, x_person_token: str | None = Header(default=None)
        ) -> dict:
            auth.check(person, x_person_token)
            check_scene_keys([key], person)
            store = self._store(session_id)
            if not is_released(store):
                raise HTTPException(409, "まとめて解析が終わるまで評価できません")
            current = store.read_json("self_report.json") or {}
            if key in current and current[key].get("by") != person:
                raise HTTPException(403, "他の参加者の評価は変えられません")
            updated = updated_self_report(current, key, person, body, int(time.time() * 1000))
            store.write_json("self_report.json", updated)
            return {k: v for k, v in updated.items() if v.get("by") == person}

        @r.put("/sessions/{session_id}/feedback")
        def feedback(
            person: str, session_id: str, body: FeedbackBody, x_person_token: str | None = Header(default=None)
        ) -> dict | None:
            auth.check(person, x_person_token)
            return self._consult.save_feedback(self._store(session_id), person, body)

        @r.post("/sessions/{session_id}/export", response_class=HTMLResponse)
        def export(
            person: str, session_id: str, body: ExportBody, x_person_token: str | None = Header(default=None)
        ) -> HTMLResponse:
            auth.check(person, x_person_token)
            check_scene_keys(body.scenes, person)
            store = self._store(session_id)
            scenes_need_release(store, body.scenes)
            req = ExportRequest(person, tuple(body.scenes), body.include_audio, body.include_ai)
            try:
                html, summary = build_report(store, req, FixedWindowSelector(body.context_ms))
            except ExportError as exc:
                raise HTTPException(409, str(exc)) from exc
            name = f"{summary['created_unix_ms']}-{person}"
            (store.dir / "exports").mkdir(exist_ok=True)
            (store.dir / "exports" / f"{name}.html").write_text(html, encoding="utf-8")
            store.write_json(f"exports/{name}.json", summary)
            filename = f"{session_id}-{name}.html"
            return HTMLResponse(html, headers={"Content-Disposition": f'attachment; filename="{filename}"'})

        @r.post("/sessions/{session_id}/consult/preview", response_class=HTMLResponse)
        def preview(
            person: str, session_id: str, body: ConsultBody, x_person_token: str | None = Header(default=None)
        ) -> HTMLResponse:
            auth.check(person, x_person_token)
            check_scene_keys(body.scenes, person)
            store = self._store(session_id)
            scenes_need_release(store, body.scenes)
            return HTMLResponse(self._consult.preview(store, person, body))

        @r.post("/sessions/{session_id}/consult/send")
        def send(
            person: str, session_id: str, body: SendBody, x_person_token: str | None = Header(default=None)
        ) -> dict:
            auth.check(person, x_person_token)
            check_scene_keys(body.scenes, person)
            store = self._store(session_id)
            scenes_need_release(store, body.scenes)
            return self._consult.send(store, person, body)

        return r
