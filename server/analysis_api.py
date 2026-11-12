"""HTTP routes for post-session analysis: transcribe(+diarize, loudness), speaker edits, AI judgement."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from .analysis.classifier import Classifier
from .analysis.pipeline import (
    AnalysisError,
    Diarizer,
    audio_offset_ms,
    classify_session,
    classify_with_speakers,
    fuse_session,
    transcribe_session,
)
from .analysis.prosody import relative_loudness
from .release import is_released, release
from .storage import SessionStore
from .transcription import Progress, Transcriber, with_speaker

log = logging.getLogger(__name__)

JobKind = Literal["transcribe", "classify", "analyze"]
JOB_KINDS: tuple[str, ...] = ("transcribe", "classify", "analyze")


class SpeakerUpdate(BaseModel):
    speaker: Literal["A", "B"] | None


class AnalyzeBody(BaseModel):
    use_ai: bool = Field(
        default=False, description="Send the transcript text to Gemini. Only when the participants opted in."
    )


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
        return {kind: self._jobs.get((session_id, kind)) for kind in JOB_KINDS}

    def _start_job(
        self, session_id: str, kind: JobKind, work: Callable[[Progress], dict], summary: Callable[[dict], dict]
    ) -> dict:
        key = (session_id, kind)
        if any((self._jobs.get((session_id, k)) or {}).get("state") == "running" for k in JOB_KINDS):
            raise HTTPException(409, "another analysis is already running for this session")
        started = int(time.time() * 1000)
        self._jobs[key] = {"state": "running", "stage": "開始", "fraction": None, "started_unix_ms": started}

        def progress(stage: str, fraction: float | None) -> None:
            """Called from the worker thread. Replaces the dict, so readers never see a half update."""
            current = self._jobs.get(key) or {}
            if current.get("state") == "running":
                rounded = None if fraction is None else round(fraction, 3)
                self._jobs[key] = {**current, "stage": stage, "fraction": rounded}

        async def run() -> None:
            try:
                result = await asyncio.to_thread(work, progress)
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

            def work(progress: Progress) -> dict:
                transcript = transcribe_session(store, self._transcriber, self._diarizer_factory(), progress)
                progress("生体データとの統合", None)
                fuse_session(store)
                return transcript

            return self._start_job(
                session_id,
                "transcribe",
                work,
                lambda t: {"segments": len(t["segments"]), "diarization": t["diarization"]},
            )

        @r.post("/analyze", status_code=202)
        async def analyze(session_id: str, body: AnalyzeBody) -> dict:
            """One button: transcribe + diarize + fuse, then (opt-in) Gemini + fuse again."""
            store = self._store(session_id)
            if self._is_recording(session_id):
                raise HTTPException(409, "stop the session before transcribing")
            try:
                audio_offset_ms(store)
            except AnalysisError as exc:
                raise HTTPException(409, str(exc)) from exc
            classifier = None
            if body.use_ai:
                try:
                    classifier = self._classifier_factory()
                except Exception as exc:
                    raise HTTPException(409, f"AI classifier unavailable: {exc}") from exc

            def work(progress: Progress) -> dict:
                transcript = transcribe_session(store, self._transcriber, self._diarizer_factory(), progress)
                if transcript["segments"]:  # silence: nothing to fuse or classify, not an error
                    progress("生体データとの統合", None)
                    fuse_session(store)
                analysis = None
                if classifier and transcript["segments"]:
                    analysis = classify_with_speakers(store, classifier, progress)
                    progress("生体データとの統合（話者を反映）", None)
                    fuse_session(store)
                summary = {
                    "segments": len(transcript["segments"]),
                    "diarization": transcript["diarization"],
                    "ai": None if analysis is None else {"engine": analysis["engine"], "candidates": len(analysis["candidates"])},
                }
                release(store, {"segments": summary["segments"], "ai": analysis is not None})
                return summary

            return self._start_job(session_id, "analyze", work, lambda summary: summary)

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
                lambda progress: (
                    progress("AI判定（Gemini）", None),
                    _classify_then_fuse(store, classifier, progress),
                )[1],
                lambda a: {"engine": a["engine"], "candidates": len(a["candidates"])},
            )

        def released_or_409(session_id: str) -> SessionStore:
            store = self._store(session_id)
            if not is_released(store):
                raise HTTPException(409, "まとめて解析が終わるまで、文字起こしは表示・編集できません")
            return store

        @r.put("/transcript/{segment_id}")
        def set_speaker(session_id: str, segment_id: int, body: SpeakerUpdate) -> dict:
            store = released_or_409(session_id)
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
            store = released_or_409(session_id)
            transcript = store.read_json("transcript.json")
            if transcript is None:
                raise HTTPException(404, "no transcript yet")
            updated = swapped_speakers(transcript)
            store.write_json("transcript.json", updated)
            return updated

        @r.post("/fuse")
        def fuse_now(session_id: str) -> dict:
            """Counts only: the result holds both people's body data, which only each person may see."""
            try:
                result = fuse_session(self._store(session_id))
                return {"rows": len(result["rows"]), "unlinked": len(result["unlinked_reactions"])}
            except AnalysisError as exc:
                raise HTTPException(409, str(exc)) from exc

        return r


def _classify_then_fuse(store: SessionStore, classifier: Classifier, progress: Progress | None = None) -> dict:
    analysis = classify_session(store, classifier, progress=progress)
    fuse_session(store)
    return analysis
