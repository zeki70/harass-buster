"""After the meeting: the person's own feedback, and an optional report they send to a consultation desk.

Rules (PROJECT_SPEC §7.6, AGENTS.md):
- Nothing is sent unless the person presses send after a preview and confirms. No automatic sending,
  no suggestion to send based on body data or AI levels.
- The person's answer is stored as given. "No problem" is never questioned or followed up.
- Only the sender's own physiology goes into the report (build_report enforces this).
- The desk is a local inbox on this PC (data/desk_inbox/). Viewing it needs HARASS_BUSTER_DESK_TOKEN.
  Other channels (mail, a real desk system) plug in as another ReportSender.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from .export.context import DEFAULT_CONTEXT_MS, FixedWindowSelector
from .export.report import Cover, ExportError, ExportRequest, build_report
from .storage import SessionStore

log = logging.getLogger(__name__)

FEEDBACK_FILE = "feedback.json"
SENT_FILE = "consult_sent.json"
REPORT_ID_PREFIX = "r"
MAX_NOTE_CHARS = 1000
MAX_SCENES = 100

Overall = Literal["fine", "bothered", "want_consult", "skip"]
OVERALL_LABELS: dict[str, str] = {
    "fine": "特に気になることはなかった",
    "bothered": "少し気になることがあった",
    "want_consult": "誰かに相談したい",
    "skip": "答えない",
}

class FeedbackBody(BaseModel):
    overall: Overall | None  # None clears the answer
    note: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)


class ConsultBody(BaseModel):
    scenes: list[str] = Field(default_factory=list, max_length=MAX_SCENES)
    include_audio: bool = False
    include_ai: bool = False
    message: str | None = Field(default=None, max_length=MAX_NOTE_CHARS)


class SendBody(ConsultBody):
    confirmed: bool = Field(description="The person saw the preview and chose to send it")


@dataclass(frozen=True)
class OutgoingReport:
    session_id: str
    by: str
    html: str
    summary: dict
    overall: str | None


class ReportSender(Protocol):
    name: str

    def send(self, report: OutgoingReport) -> str:
        """Deliver the report; return a receipt id. Raise OSError if it could not be delivered."""
        ...


class LocalDeskInbox:
    """A folder on this PC standing in for the desk during mock sessions."""

    name = "local_inbox"

    def __init__(self, root: Path, clock_ms: Callable[[], int] = lambda: int(time.time() * 1000)) -> None:
        self.root = root
        self._clock_ms = clock_ms

    def send(self, report: OutgoingReport) -> str:
        received = self._clock_ms()
        report_id = f"{REPORT_ID_PREFIX}{received}-{secrets.token_hex(4)}"
        target = self.root / report_id
        target.mkdir(parents=True, exist_ok=False)
        (target / "report.html").write_text(report.html, encoding="utf-8")
        meta = {
            "report_id": report_id,
            "received_unix_ms": received,
            "session_id": report.session_id,
            "by": report.by,
            "overall": report.overall,
            "scenes": len(report.summary.get("ranges", [])),
            "include_audio": report.summary.get("include_audio", False),
        }
        (target / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return report_id

    def list(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        metas = []
        for d in sorted(self.root.iterdir(), reverse=True):
            meta = d / "meta.json"
            if d.is_dir() and meta.exists():
                metas.append(json.loads(meta.read_text(encoding="utf-8")))
        return metas

    def html(self, report_id: str) -> str:
        if not _valid_report_id(report_id):
            raise FileNotFoundError(report_id)
        path = self.root / report_id / "report.html"
        if not path.exists():
            raise FileNotFoundError(report_id)
        return path.read_text(encoding="utf-8")


def _valid_report_id(report_id: str) -> bool:
    head, _, tail = report_id.partition("-")
    return (
        head.startswith(REPORT_ID_PREFIX)
        and head[1:].isdigit()
        and len(tail) == 8
        and all(c in "0123456789abcdef" for c in tail)
    )


def updated_feedback(current: dict, person: str, body: FeedbackBody, now_ms: int) -> dict:
    if body.overall is None:
        return {k: v for k, v in current.items() if k != person}
    entry = {"overall": body.overall, "updated_unix_ms": now_ms}
    if body.note and body.note.strip():
        entry = {**entry, "note": body.note.strip()}
    return {**current, person: entry}


def cover_for(feedback: dict, person: str, body: ConsultBody) -> Cover | None:
    """None when the person wrote nothing, so a report with no scenes is refused as empty."""
    mine = feedback.get(person) or {}
    overall = mine.get("overall")
    cover = Cover(
        overall_label=OVERALL_LABELS.get(overall) if overall and overall != "skip" else None,
        feedback_note=mine.get("note"),
        message=body.message.strip() if body.message and body.message.strip() else None,
    )
    return cover if any((cover.overall_label, cover.feedback_note, cover.message)) else None


class ConsultService:
    def __init__(
        self,
        is_recording: Callable[[str], bool],
        sender: ReportSender | None,
        inbox: LocalDeskInbox | None,
        desk_token: str | None,
        open_desk: bool = False,
    ) -> None:
        self._is_recording = is_recording
        self._sender = sender
        self._inbox = inbox
        self._open_desk = open_desk
        self._desk_token = desk_token

    @property
    def desk_available(self) -> bool:
        return self._sender is not None and (bool(self._desk_token) or self._open_desk)

    def _report(self, store: SessionStore, person: str, body: ConsultBody) -> tuple[str, dict, str | None]:
        if self._is_recording(store.session_id):
            raise HTTPException(409, "stop the session first")
        feedback = store.read_json(FEEDBACK_FILE) or {}
        req = ExportRequest(person, tuple(body.scenes), body.include_audio, body.include_ai)
        try:
            html, summary = build_report(
                store, req, FixedWindowSelector(DEFAULT_CONTEXT_MS), cover_for(feedback, person, body)
            )
        except ExportError as exc:
            raise HTTPException(409, str(exc)) from exc
        return html, summary, (feedback.get(person) or {}).get("overall")

    def save_feedback(self, store: SessionStore, person: str, body: FeedbackBody) -> dict | None:
        updated = updated_feedback(store.read_json(FEEDBACK_FILE) or {}, person, body, int(time.time() * 1000))
        store.write_json(FEEDBACK_FILE, updated)
        return updated.get(person)

    def preview(self, store: SessionStore, person: str, body: ConsultBody) -> str:
        html, _, _ = self._report(store, person, body)
        return html

    def send(self, store: SessionStore, person: str, body: SendBody) -> dict:
        if not body.confirmed:
            raise HTTPException(400, "the person must confirm after seeing the preview")
        if not self.desk_available:
            raise HTTPException(503, "相談窓口が設定されていません")
        html, summary, overall = self._report(store, person, body)
        report = OutgoingReport(store.session_id, person, html, summary, overall)
        try:
            receipt = self._sender.send(report)
        except OSError as exc:
            log.exception("could not deliver report for %s", store.session_id)
            raise HTTPException(502, "送信できませんでした。時間をおいて再度お試しください") from exc
        sent_at = int(time.time() * 1000)
        record = {"receipt": receipt, "sent_unix_ms": sent_at, "by": person, "channel": self._sender.name,
                  "ranges": summary["ranges"], "include_audio": body.include_audio, "include_ai": body.include_ai}
        store.write_json(SENT_FILE, [*(store.read_json(SENT_FILE) or []), record])
        log.info("report %s sent for %s by %s", receipt, store.session_id, person)
        return {"receipt": receipt, "sent_unix_ms": sent_at}

    def _require_desk_token(self, token: str | None) -> None:
        if self._open_desk and not self._desk_token and self._inbox is not None:
            return  # demo mode without a desk token: the inbox opens without one
        if not self._desk_token or self._inbox is None:
            raise HTTPException(503, "desk inbox is not configured (set HARASS_BUSTER_DESK_TOKEN)")
        if not hmac.compare_digest(token or "", self._desk_token):
            raise HTTPException(401, "bad desk token")

    def desk_router(self) -> APIRouter:
        r = APIRouter(prefix="/api/desk")

        @r.get("/status")
        def status() -> dict:
            return {"available": self.desk_available}

        @r.get("/reports")
        def reports(x_desk_token: str | None = Header(default=None)) -> list[dict]:
            self._require_desk_token(x_desk_token)
            return self._inbox.list()

        @r.get("/reports/{report_id}", response_class=HTMLResponse)
        def report(report_id: str, x_desk_token: str | None = Header(default=None)) -> HTMLResponse:
            self._require_desk_token(x_desk_token)
            try:
                return HTMLResponse(self._inbox.html(report_id))
            except FileNotFoundError as exc:
                raise HTTPException(404, "report not found") from exc

        return r
