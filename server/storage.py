"""Session files under data/sessions/<session_id>/ (layout: PROJECT_SPEC §6.4)."""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import IO

from .schemas import DEVICE_IDS

SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
REPLACE_RETRIES = 20
REPLACE_RETRY_S = 0.05
LIVE_SIGNALS_FILE = "live_signals.jsonl"
LIVE_SIGNALS_KEY = "live_signals"


class InvalidSessionId(ValueError):
    pass


def validate_session_id(session_id: str) -> str:
    if not SESSION_ID_RE.fullmatch(session_id):
        raise InvalidSessionId("session_id must match [A-Za-z0-9][A-Za-z0-9_-]{0,63}")
    return session_id


class SessionStore:
    """Owns one session directory. Appends sensor rows; writes JSON documents atomically."""

    def __init__(self, root: Path, session_id: str) -> None:
        self.session_id = validate_session_id(session_id)
        self.dir = root / self.session_id
        self._handles: dict[str, IO[str]] = {}
        self._lock = threading.Lock()
        self._closed = False

    def create(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=False)

    def sensor_path(self, device_id: str) -> Path:
        if device_id not in DEVICE_IDS:
            raise ValueError(f"unknown device_id {device_id!r}")
        return self.dir / f"sensor_{device_id}.jsonl"

    def append_sensor(self, device_id: str, rows: list[dict]) -> None:
        if not rows:
            return
        with self._lock:
            if self._closed:  # an envelope still in flight when the session stopped
                return
            handle = self._handles.get(device_id)
            if handle is None:
                handle = self.sensor_path(device_id).open("a", encoding="utf-8")
                self._handles[device_id] = handle
            handle.write("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows))
            handle.flush()

    def append_live_signal(self, row: dict) -> None:
        """Which sign fired when. Kept out of the API: other people only ever see the LED count."""
        with self._lock:
            if self._closed:
                return
            handle = self._handles.get(LIVE_SIGNALS_KEY)
            if handle is None:
                handle = (self.dir / LIVE_SIGNALS_FILE).open("a", encoding="utf-8")
                self._handles[LIVE_SIGNALS_KEY] = handle
            handle.write(json.dumps(row, separators=(",", ":")) + "\n")
            handle.flush()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for handle in self._handles.values():
                handle.close()
            self._handles.clear()

    def write_json(self, name: str, payload: object) -> None:
        target = self.dir / name
        tmp = target.with_suffix(target.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        # Windows refuses to replace a file another thread is reading; retry briefly.
        for attempt in range(REPLACE_RETRIES):
            try:
                tmp.replace(target)
                return
            except PermissionError:
                if attempt == REPLACE_RETRIES - 1:
                    raise
                time.sleep(REPLACE_RETRY_S)

    def read_json(self, name: str) -> object | None:
        path = self.dir / name
        if not path.exists():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def iter_sensor(self, device_id: str) -> Iterator[dict]:
        path = self.sensor_path(device_id)
        if not path.exists():
            return
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    yield json.loads(line)


def open_existing(root: Path, session_id: str) -> SessionStore:
    store = SessionStore(root, session_id)
    if not store.dir.is_dir():
        raise FileNotFoundError(session_id)
    return store


def list_sessions(root: Path) -> list[dict]:
    if not root.is_dir():
        return []
    out = []
    for d in sorted(root.iterdir(), reverse=True):
        manifest = d / "manifest.json"
        if d.is_dir() and manifest.exists():
            out.append(json.loads(manifest.read_text(encoding="utf-8")))
    return out
