"""harass-buster PC server: device WebSockets, session control, recording, transcription, web UI.

Run:  python -m server.main            (see README for options)
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import logging
import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import debug_feed
from .analysis.classifier import Classifier, GeminiClassifier
from .analysis.diarization import SherpaDiarizer, models_present
from .analysis.pipeline import Diarizer
from .analysis_api import AnalysisService
from .audio_capture import MicRecorder
from .schemas import DEVICE_IDS, DeviceId, parse_envelope
from .session import RecorderFactory, SessionError, SessionManager, now_ms
from .storage import InvalidSessionId, list_sessions, open_existing
from .timeline import DEFAULT_MAX_POINTS, device_series
from .transcription import Transcriber, WhisperTranscriber

log = logging.getLogger("harass_buster")

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"
DEFAULT_DATA_DIR = ROOT / "data" / "sessions"
STATUS_INTERVAL_S = 1.0
STRAY_STATUSES = (404, 405)
IGNORED_PATHS = ("/favicon.ico",)
BINARY_ERROR = "binary frame: send JSON as a text message"


class StartRequest(BaseModel):
    session_id: str | None = None
    record_audio: bool = True
    consent_confirmed: bool = Field(description="Both participants agreed (PROJECT_SPEC §10)")
    note: str | None = Field(default=None, max_length=200)
    body_led_people: tuple[DeviceId, ...] = Field(
        default=(), description="People who agreed to let their body sign light the LED"
    )


class BodyOptIn(BaseModel):
    enabled: bool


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
    diarizer_factory: Callable[[], Diarizer | None] | None = None,
    classifier_factory: Callable[[], Classifier] | None = None,
) -> FastAPI:
    manager = SessionManager(data_dir, recorder_factory)
    hub = UiHub()
    debug_hub = UiHub()
    debug_history = debug_feed.History()

    async def show_debug(message: dict) -> None:
        debug_history.add(message)
        await debug_hub.broadcast(message)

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

    app = FastAPI(title="harass-buster", lifespan=lifespan)

    @app.middleware("http")
    async def show_stray_requests(request: Request, call_next):
        response = await call_next(request)
        if response.status_code in STRAY_STATUSES and request.url.path not in IGNORED_PATHS:
            client = request.client.host if request.client else "?"
            await show_debug(
                debug_feed.stray_http(
                    request.method, request.url.path, response.status_code, client, now_ms()
                )
            )
        return response

    def store_or_404(session_id: str):
        try:
            return open_existing(data_dir, session_id)
        except (InvalidSessionId, FileNotFoundError) as exc:
            raise HTTPException(404, "session not found") from exc

    analysis = AnalysisService(
        store_or_404,
        lambda sid: manager.active is not None and manager.active.session_id == sid,
        transcriber or WhisperTranscriber(),
        diarizer_factory or _default_diarizer_factory(),
        classifier_factory or GeminiClassifier,
    )
    app.include_router(analysis.router())

    # ---- devices -------------------------------------------------------
    @app.websocket("/ws/device/{device_id}")
    async def device_ws(ws: WebSocket, device_id: str, token: str | None = None) -> None:
        if device_id not in DEVICE_IDS:
            await show_debug(debug_feed.link(device_id, "refused", now_ms(), "unknown device_id"))
            await ws.close(code=4404, reason="unknown device_id")
            return
        if device_token and not hmac.compare_digest(token or "", device_token):
            await show_debug(debug_feed.link(device_id, "refused", now_ms(), "bad token"))
            await ws.close(code=4401, reason="bad token")
            return
        await ws.accept()
        log.info("device %s connected from %s", device_id, ws.client)
        await show_debug(debug_feed.link(device_id, "connected", now_ms()))
        try:
            while True:
                frame = await ws.receive()
                if frame["type"] == "websocket.disconnect":
                    raise WebSocketDisconnect(frame.get("code", 1000))
                raw = frame.get("text")
                if raw is None:
                    await ws.send_json({"ok": False, "error": BINARY_ERROR})
                    await show_debug(
                        debug_feed.rejected_binary(device_id, frame.get("bytes") or b"", BINARY_ERROR, now_ms())
                    )
                    continue
                try:
                    envelope = parse_envelope(raw)
                except ValueError as exc:
                    await ws.send_json({"ok": False, "error": str(exc)})
                    await show_debug(debug_feed.rejected(device_id, raw, str(exc), now_ms()))
                    continue
                if envelope.device_id != device_id:
                    reason = "device_id does not match URL"
                    await show_debug(debug_feed.rejected(device_id, raw, reason, now_ms()))
                    await ws.close(code=4400, reason=reason)
                    return
                recv_ms = now_ms()
                rows = manager.ingest(envelope, recv_ms)
                reply = {"ok": True, "n": len(envelope.records), "led": manager.led_for(device_id)}
                await ws.send_json(reply)
                await hub.broadcast(_live_message(device_id, rows, manager.clock_offset(device_id)))
                await show_debug(debug_feed.received(envelope, raw, reply, recv_ms))
        except WebSocketDisconnect:
            log.info("device %s disconnected", device_id)
            await show_debug(debug_feed.link(device_id, "disconnected", now_ms()))

    # ---- browser -------------------------------------------------------
    @app.websocket("/ws/ui")
    async def ui_ws(ws: WebSocket) -> None:
        await hub.add(ws)
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            hub.remove(ws)

    @app.websocket("/ws/debug")
    async def debug_ws(ws: WebSocket) -> None:
        await debug_hub.add(ws)
        try:
            for message in debug_history.replay():  # what arrived before this screen was opened
                await ws.send_json(message)
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            debug_hub.remove(ws)

    @app.websocket("/{stray_path:path}")
    async def stray_ws(ws: WebSocket, stray_path: str) -> None:
        await show_debug(debug_feed.link("?", "refused", now_ms(), f"unknown WebSocket path: /{stray_path}"))
        await ws.close(code=4404, reason="unknown path")

    @app.get("/api/status")
    def status() -> dict:
        return manager.status()

    @app.post("/api/sessions")
    def start_session(req: StartRequest) -> dict:
        if not req.consent_confirmed:
            raise HTTPException(400, "participants' consent must be confirmed before recording")
        try:
            active = manager.start(req.session_id, req.record_audio, req.note, req.body_led_people)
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

    @app.post("/api/sessions/baseline-end")
    def baseline_end() -> dict:
        try:
            return manager.mark_baseline_end()
        except SessionError as exc:
            raise HTTPException(409, str(exc)) from exc

    # ---- live LED ------------------------------------------------------
    def require_person(person: str) -> None:
        if person not in DEVICE_IDS:
            raise HTTPException(404, "unknown person")

    @app.post("/api/live/button/{person}")
    async def live_button(person: str) -> dict:
        require_person(person)
        try:
            state = manager.press_button(person)
        except SessionError as exc:
            raise HTTPException(409, str(exc)) from exc
        await hub.broadcast({"kind": "live", **state})
        return {"led": state["led"]}

    @app.put("/api/live/body-opt-in/{person}")
    async def live_body_opt_in(person: str, body: BodyOptIn) -> dict:
        require_person(person)
        try:
            state = manager.set_body_opt_in(person, body.enabled)
        except SessionError as exc:
            raise HTTPException(409, str(exc)) from exc
        await hub.broadcast({"kind": "live", **state})
        return state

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
            "analysis": store.read_json("analysis.json"),
            "candidates": store.read_json("candidates.json"),
            "self_report": store.read_json("self_report.json"),
            "scenario_truth": store.read_json("scenario_truth.json"),
            "jobs": analysis.jobs_for(session_id),
        }

    @app.get("/api/sessions/{session_id}/audio")
    def audio(session_id: str) -> FileResponse:
        path = store_or_404(session_id).dir / "audio.wav"
        if not path.exists():
            raise HTTPException(404, "no audio for this session")
        return FileResponse(path, media_type="audio/wav")

    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


def _default_diarizer_factory() -> Callable[[], Diarizer | None]:
    """Build the sherpa-onnx diarizer once, on first use; None if models are not installed."""
    cache: dict[str, Diarizer | None] = {}

    def get() -> Diarizer | None:
        if "d" not in cache:
            cache["d"] = SherpaDiarizer() if models_present() else None
            if cache["d"] is None:
                log.warning("speaker diarization disabled: models not found")
        return cache["d"]

    return get


def load_env_file(path: Path) -> None:
    """Minimal .env reader (KEY=VALUE lines). Existing environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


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

    parser = argparse.ArgumentParser(description="harass-buster PC server")
    parser.add_argument("--host", default="0.0.0.0", help="0.0.0.0 so devices on the LAN can connect")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--no-audio", action="store_true", help="disable microphone recording")
    parser.add_argument("--mic", default=None, help="input device index or name (default: OS default)")
    args = parser.parse_args()

    load_env_file(ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    mic = int(args.mic) if args.mic and args.mic.isdigit() else args.mic
    app = create_app(
        data_dir=args.data_dir,
        recorder_factory=None if args.no_audio else (lambda p: MicRecorder(p, mic)),
        device_token=os.environ.get("HARASS_BUSTER_DEVICE_TOKEN") or None,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
