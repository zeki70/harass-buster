"""HTTP routes for post-session analysis: transcribe(+diarize, loudness), speaker edits, AI judgement."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .analysis.classifier import Classifier
from .analysis.pipeline import (
    AnalysisError,
    Diarizer,
    audio_offset_ms,
    classify_session,
    fuse_session,
    transcribe_session,
)
from .analysis.prosody import relative_loudness
from .export.context import DEFAULT_CONTEXT_MS, MAX_CONTEXT_MS, FixedWindowSelector
from .export.report import ExportError, ExportRequest, build_report
from .storage import SessionStore
from .transcription import Transcriber, with_speaker

log = logging.getLogger(__name__)

JobKind = Literal["transcribe", "classify"]


class SpeakerUpdate(BaseModel):
    speaker: Literal["A", "B"] | None


class SelfReport(BaseModel):
    answer: Literal["discomfort", "no_discomfort", "unsure"] | None
    by: Literal["A", "B"]
    note: str | None = Field(default=None, max_length=500)


class ExportBody(BaseModel):
    by: Literal["A", "B"]
    scenes: list[str] = Field(min_length=1, max_length=100)
    include_audio: bool = False
    include_ai: bool = False
    context_ms: int = Field(default=DEFAULT_CONTEXT_MS, ge=0, le=MAX_CONTEXT_MS)


SELF_REPORT_KEY_RE = re.compile(r"^(seg:\d{1,6}|rx:[AB]:\d{1,9})$")


def with_recomputed_loudness(transcript: dict) -> dict:
    segs = transcript["segments"]
    loud = relative_loudness([s.get("level_dbfs") for s in segs], [s.get("speaker") for s in segs])
    return {**transcript, "segments": [{**s, "loud_db": ld} for s, ld in zip(segs, loud)]}


def swapped_speakers(transcript: dict) -> dict:
    swap = {"A": "B", "B": "A"}
    return with_recomputed_loudness(
        {
            **transcript,
            "segments": [{**s, "speaker": swap.get(s.get("speaker"), s.get("speaker"))} for s in transcript["segments"]],
        }
    )


class AnalysisService:
    def __init__(
        self,
        store_or_404: Callable[[str], SessionStore],
        is_recording: Callable[[str], bool],
        transcriber: Transcriber,
        diarizer_factory: Callable[[], Diarizer | None],
        classifier_factory: Callable[[], Classifier],
    ) -> None:
        self._store = store_or_404
        self._is_recording = is_recording
        self._transcriber = transcriber
        self._diarizer_factory = diarizer_factory
        self._classifier_factory = classifier_factory
        self._jobs: dict[tuple[str, str], dict] = {}

    def jobs_for(self, session_id: str) -> dict:
        return {kind: self._jobs.get((session_id, kind)) for kind in ("transcribe", "classify")}

    def _start_job(self, session_id: str, kind: JobKind, work: Callable[[], dict], summary: Callable[[dict], dict]) -> dict:
        key = (session_id, kind)
        if (self._jobs.get(key) or {}).get("state") == "running":
            raise HTTPException(409, f"{kind} already running")
        self._jobs[key] = {"state": "running"}

        async def run() -> None:
            try:
                result = await asyncio.to_thread(work)
                self._jobs[key] = {"state": "done", **summary(result)}
            except Exception as exc:
                log.exception("%s failed for %s", kind, session_id)
                self._jobs[key] = {"state": "error", "error": str(exc)}

        asyncio.create_task(run())
        return self._jobs[key]

    def router(self) -> APIRouter:
        r = APIRouter(prefix="/api/sessions/{session_id}")

        @r.post("/transcribe", status_code=202)
        async def transcribe(session_id: str) -> dict:
            store = self._store(session_id)
            if self._is_recording(session_id):
                raise HTTPException(409, "stop the session before transcribing")
            try:
                audio_offset_ms(store)
            except AnalysisError as exc:
                raise HTTPException(409, str(exc)) from exc

            def work() -> dict:
                transcript = transcribe_session(store, self._transcriber, self._diarizer_factory())
                fuse_session(store)
                return transcript

            return self._start_job(
                session_id,
                "transcribe",
                work,
                lambda t: {"segments": len(t["segments"]), "diarization": t["diarization"]},
            )

        @r.post("/classify", status_code=202)
        async def classify(session_id: str) -> dict:
            store = self._store(session_id)
            if not (store.read_json("transcript.json") or {}).get("segments"):
                raise HTTPException(409, "transcribe first")
            try:
                classifier = self._classifier_factory()
            except Exception as exc:
                raise HTTPException(409, f"AI classifier unavailable: {exc}") from exc
            return self._start_job(
                session_id,
                "classify",
                lambda: _classify_then_fuse(store, classifier),
                lambda a: {"engine": a["engine"], "candidates": len(a["candidates"])},
            )

        @r.put("/transcript/{segment_id}")
        def set_speaker(session_id: str, segment_id: int, body: SpeakerUpdate) -> dict:
            store = self._store(session_id)
            transcript = store.read_json("transcript.json")
            if transcript is None:
                raise HTTPException(404, "no transcript yet")
            try:
                updated = with_speaker(transcript, segment_id, body.speaker)
            except KeyError as exc:
                raise HTTPException(404, "segment not found") from exc
            updated = with_recomputed_loudness(updated)
            store.write_json("transcript.json", updated)
            return updated

        @r.post("/transcript/swap-speakers")
        def swap(session_id: str) -> dict:
            store = self._store(session_id)
            transcript = store.read_json("transcript.json")
            if transcript is None:
                raise HTTPException(404, "no transcript yet")
            updated = swapped_speakers(transcript)
            store.write_json("transcript.json", updated)
            return updated

        @r.post("/fuse")
        def fuse_now(session_id: str) -> dict:
            try:
                return fuse_session(self._store(session_id))
            except AnalysisError as exc:
                raise HTTPException(409, str(exc)) from exc

        @r.put("/self-report/{key}")
        def self_report(session_id: str, key: str, body: SelfReport) -> dict:
            if not SELF_REPORT_KEY_RE.fullmatch(key):
                raise HTTPException(422, "key must be seg:<id> or rx:<A|B>:<ms>")
            store = self._store(session_id)
            current = store.read_json("self_report.json") or {}
            if body.answer is None:
                updated = {k: v for k, v in current.items() if k != key}
            else:
                entry = {"answer": body.answer, "by": body.by, "updated_unix_ms": int(time.time() * 1000)}
                if body.note:
                    entry["note"] = body.note
                updated = {**current, key: entry}
            store.write_json("self_report.json", updated)
            return updated

        @r.post("/export", response_class=HTMLResponse)
        def export(session_id: str, body: ExportBody) -> HTMLResponse:
            store = self._store(session_id)
            if any(not SELF_REPORT_KEY_RE.fullmatch(k) for k in body.scenes):
                raise HTTPException(422, "scenes must be seg:<id> or rx:<A|B>:<ms>")
            req = ExportRequest(body.by, tuple(body.scenes), body.include_audio, body.include_ai)
            try:
                html, summary = build_report(store, req, FixedWindowSelector(body.context_ms))
            except ExportError as exc:
                raise HTTPException(409, str(exc)) from exc
            name = f"{summary['created_unix_ms']}-{body.by}"
            out_dir = store.dir / "exports"
            out_dir.mkdir(exist_ok=True)
            (out_dir / f"{name}.html").write_text(html, encoding="utf-8")
            store.write_json(f"exports/{name}.json", summary)
            filename = f"{session_id}-{name}.html"
            return HTMLResponse(html, headers={"Content-Disposition": f'attachment; filename="{filename}"'})

        return r


def _classify_then_fuse(store: SessionStore, classifier: Classifier) -> dict:
    analysis = classify_session(store, classifier)
    fuse_session(store)
    return analysis
