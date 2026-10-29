"""Re:Speak PC server: device WebSockets, session control, recording, transcription, web UI.

Run:  python -m server.main            (see README for options)
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .audio_capture import MicRecorder
from .schemas import DEVICE_IDS, parse_envelope
from .session import RecorderFactory, SessionError, SessionManager, now_ms
from .storage import InvalidSessionId, list_sessions, open_existing
from .timeline import DEFAULT_MAX_POINTS, device_series
from .transcription import Transcriber, WhisperTranscriber, to_transcript, with_speaker

log = logging.getLogger("respeak")

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
DEFAULT_DATA_DIR = ROOT / "data" / "sessions"
STATUS_INTERVAL_S = 1.0


class StartRequest(BaseModel):
    session_id: str | None = None
    record_audio: bool = True
    consent_confirmed: bool = Field(description="Both participants agreed (PROJECT_SPEC §10)")
    note: str | None = Field(default=None, max_length=200)


class SpeakerUpdate(BaseModel):
    speaker: Literal["A", "B"] | None


class UiHub:
    """Fan-out of live samples/status to browser tabs."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()

    async def add(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients = self._clients | {ws}

    def remove(self, ws: WebSocket) -> None:
        self._clients = self._clients - {ws}

    async def broadcast(self, message: dict) -> None:
        if not self._clients:
            return
        text = json.dumps(message, separators=(",", ":"))
        dead = set()
        for ws in self._clients:
            try:
                await ws.send_text(text)
            except (WebSocketDisconnect, RuntimeError):
                dead.add(ws)
        self._clients = self._clients - dead


def create_app(
    data_dir: Path = DEFAULT_DATA_DIR,
    recorder_factory: RecorderFactory | None = MicRecorder,
    transcriber: Transcriber | None = None,
    device_token: str | None = None,
) -> FastAPI:
    manager = SessionManager(data_dir, recorder_factory)
    hub = UiHub()
    engine = transcriber or WhisperTranscriber()
    jobs: dict[str, dict] = {}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        async def push_status() -> None:
            while True:
                await hub.broadcast({"kind": "status", **manager.status()})
                await asyncio.sleep(STATUS_INTERVAL_S)

        task = asyncio.create_task(push_status())
        yield
        task.cancel()
        if manager.active is not None:
            manager.stop()

    app = FastAPI(title="Re:Speak", lifespan=lifespan)

    def store_or_404(session_id: str):
        try:
            return open_existing(data_dir, session_id)
        except (InvalidSessionId, FileNotFoundError) as exc:
            raise HTTPException(404, "session not found") from exc

    # ---- devices -------------------------------------------------------
    @app.websocket("/ws/device/{device_id}")
    async def device_ws(ws: WebSocket, device_id: str, token: str | None = None) -> None:
        if device_id not in DEVICE_IDS:
            await ws.close(code=4404, reason="unknown device_id")
            return
        if device_token and not hmac.compare_digest(token or "", device_token):
            await ws.close(code=4401, reason="bad token")
            return
        await ws.accept()
        log.info("device %s connected from %s", device_id, ws.client)
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    envelope = parse_envelope(raw)
                except ValueError as exc:
                    await ws.send_json({"ok": False, "error": str(exc)})
                    continue
                if envelope.device_id != device_id:
                    await ws.close(code=4400, reason="device_id does not match URL")
                    return
                rows = manager.ingest(envelope, now_ms())
                await ws.send_json({"ok": True, "n": len(rows)})
                await hub.broadcast(_live_message(device_id, rows, manager.clock_offset(device_id)))
        except WebSocketDisconnect:
            log.info("device %s disconnected", device_id)

    # ---- browser -------------------------------------------------------
    @app.websocket("/ws/ui")
    async def ui_ws(ws: WebSocket) -> None:
        await hub.add(ws)
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            hub.remove(ws)

    @app.get("/api/status")
    def status() -> dict:
        return manager.status()

    @app.post("/api/sessions")
    def start_session(req: StartRequest) -> dict:
        if not req.consent_confirmed:
            raise HTTPException(400, "participants' consent must be confirmed before recording")
        try:
            active = manager.start(req.session_id, req.record_audio, req.note)
        except (SessionError, InvalidSessionId) as exc:
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:  # e.g. no microphone / permission denied
            log.exception("failed to start session")
            raise HTTPException(500, f"could not start session: {exc}") from exc
        return {"session_id": active.session_id, "start_unix_ms": active.start_unix_ms}

    @app.post("/api/sessions/stop")
    def stop_session() -> dict:
        try:
            return manager.stop()
        except SessionError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/sessions")
    def sessions() -> list[dict]:
        return list_sessions(data_dir)

    @app.get("/api/sessions/{session_id}/timeline")
    def timeline(session_id: str, max_points: int = Query(DEFAULT_MAX_POINTS, ge=100, le=50_000)) -> dict:
        store = store_or_404(session_id)
        manifest = store.read_json("manifest.json") or {}
        start = manifest.get("start_unix_ms")
        if start is None:
            raise HTTPException(500, "manifest has no start time")
        return {
            "manifest": manifest,
            "devices": {
                d: device_series(list(store.iter_sensor(d)), start, max_points) for d in DEVICE_IDS
            },
            "transcript": store.read_json("transcript.json"),
            "transcription_job": jobs.get(session_id),
        }

    @app.get("/api/sessions/{session_id}/audio")
    def audio(session_id: str) -> FileResponse:
        path = store_or_404(session_id).dir / "audio.wav"
        if not path.exists():
            raise HTTPException(404, "no audio for this session")
        return FileResponse(path, media_type="audio/wav")

    @app.post("/api/sessions/{session_id}/transcribe", status_code=202)
    async def transcribe(session_id: str) -> dict:
        store = store_or_404(session_id)
        if manager.active is not None and manager.active.session_id == session_id:
            raise HTTPException(409, "stop the session before transcribing")
        manifest = store.read_json("manifest.json") or {}
        audio_meta = manifest.get("audio") or {}
        wav = store.dir / "audio.wav"
        if not wav.exists() or audio_meta.get("start_unix_ms") is None:
            raise HTTPException(409, "this session has no usable audio")
        if jobs.get(session_id, {}).get("state") == "running":
            raise HTTPException(409, "transcription already running")
        offset = audio_meta["start_unix_ms"] - manifest["start_unix_ms"]
        jobs[session_id] = {"state": "running", "engine": engine.name}

        async def run() -> None:
            try:
                segments = await asyncio.to_thread(engine.transcribe, wav)
                store.write_json("transcript.json", to_transcript(segments, offset, engine.name))
                jobs[session_id] = {"state": "done", "engine": engine.name, "segments": len(segments)}
            except Exception as exc:
                log.exception("transcription failed for %s", session_id)
                jobs[session_id] = {"state": "error", "engine": engine.name, "error": str(exc)}

        asyncio.create_task(run())
        return jobs[session_id]

    @app.put("/api/sessions/{session_id}/transcript/{segment_id}")
    def set_speaker(session_id: str, segment_id: int, body: SpeakerUpdate) -> dict:
        store = store_or_404(session_id)
        transcript = store.read_json("transcript.json")
        if transcript is None:
            raise HTTPException(404, "no transcript yet")
        try:
            updated = with_speaker(transcript, segment_id, body.speaker)
        except KeyError as exc:
            raise HTTPException(404, "segment not found") from exc
        store.write_json("transcript.json", updated)
        return updated

    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


def _live_message(device_id: str, rows: list[dict], offset: int | None) -> dict:
    off = offset or 0
    return {
        "kind": "samples",
        "device_id": device_id,
        "gsr": [[r["device_ms"] + off, r["adc"]] for r in rows if r["type"] == "gsr"],
        "ppg": [[r["device_ms"] + off, r["ir"]] for r in rows if r["type"] == "ppg"],
    }


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="Re:Speak PC server")
    parser.add_argument("--host", default="0.0.0.0", help="0.0.0.0 so devices on the LAN can connect")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--no-audio", action="store_true", help="disable microphone recording")
    parser.add_argument("--mic", default=None, help="input device index or name (default: OS default)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    mic = int(args.mic) if args.mic and args.mic.isdigit() else args.mic
    app = create_app(
        data_dir=args.data_dir,
        recorder_factory=None if args.no_audio else (lambda p: MicRecorder(p, mic)),
        device_token=os.environ.get("RESPEAK_DEVICE_TOKEN") or None,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
