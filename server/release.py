"""Results are shown only after the one-button analysis ("まとめて解析") has finished.

Until then nobody, operator included, sees the transcript, the AI's reading or the reactions, so the
results come out all at once and nobody reads a half-done analysis. Running ① alone does not release.
Sessions analysed before this rule existed need the button pressed once.
"""

from __future__ import annotations

import time

from .storage import SessionStore

RELEASE_FILE = "release.json"


def is_released(store: SessionStore) -> bool:
    return store.read_json(RELEASE_FILE) is not None


def release(store: SessionStore, summary: dict) -> None:
    store.write_json(RELEASE_FILE, {"released_unix_ms": int(time.time() * 1000), "by": "analyze", **summary})
