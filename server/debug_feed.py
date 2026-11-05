"""Messages for the hardware debug screen (web/debug.html): everything a device sent, as sent.

This is the one deliberate exception to "no breakdown on screens" (PROJECT_SPEC §7.5), for mock
sessions only. The screen must not be open where a participant can see it.
"""

from __future__ import annotations

import json
from collections import deque

from .schemas import DeviceEnvelope

MAX_RAW_CHARS = 20_000
MAX_BYTES_SHOWN = 256
MAX_NAME_CHARS = 200
GSR_SCALE_MAX = 1023
HISTORY_SIZE = 300
ROUTINE_RECORDS = {"gsr", "ppg"}

_COMMON_KEYS = {"type", "seq", "device_ms"}
_RECORD_KEYS = {
    "hello": _COMMON_KEYS | {"fw"},
    "gsr": _COMMON_KEYS | {"adc"},
    "ppg": _COMMON_KEYS | {"ir", "red"},
    "status": _COMMON_KEYS | {"code", "detail"},
    "sign": _COMMON_KEYS | {"source"},
}


def is_notable(message: dict) -> bool:
    """Anything but plain sensor data, which arrives too fast to keep for long."""
    if message["kind"] != "received":
        return True
    types = {record.get("type") for record in message["records"]}
    return bool(message["warnings"]) or bool(types - ROUTINE_RECORDS)


class History:
    """What a debug screen opened later should still see. Rare messages get their own room."""

    def __init__(self, size: int = HISTORY_SIZE) -> None:
        self._count = 0
        self._recent: deque[tuple[int, dict]] = deque(maxlen=size)
        self._notable: deque[tuple[int, dict]] = deque(maxlen=size)

    def add(self, message: dict) -> None:
        self._count += 1
        target = self._notable if is_notable(message) else self._recent
        target.append((self._count, message))

    def replay(self) -> list[dict]:
        return [message for _, message in sorted((*self._recent, *self._notable), key=lambda item: item[0])]


def warnings(raw: dict) -> list[str]:
    """Things the server accepts or ignores, but that break the spec."""
    found = [f"未定義のキー: {key}" for key in sorted(set(raw) - set(DeviceEnvelope.model_fields))]
    if raw.get("v") == 1:
        found.append("v:1 は古い形式（現在は v:2）")
    for index, record in enumerate(raw.get("records", [])):
        found.extend(_record_warnings(index, record))
    return found


def _record_warnings(index: int, record: dict) -> list[str]:
    kind = record.get("type")
    found = [
        f"records[{index}] ({kind}) 未定義のキー: {key}"
        for key in sorted(set(record) - _RECORD_KEYS.get(kind, set(record)))
    ]
    if kind == "gsr" and record.get("adc", 0) > GSR_SCALE_MAX:
        found.append(f"records[{index}] gsr.adc が {GSR_SCALE_MAX} を超えている: {record['adc']}")
    if kind == "hello" and record.get("seq") != 0:
        found.append(f"records[{index}] hello の seq が 0 でない: {record.get('seq')}")
    return found


def received(envelope: DeviceEnvelope, raw: str, reply: dict, recv_ms: int) -> dict:
    parsed = json.loads(raw)
    return {
        "kind": "received",
        "device_id": envelope.device_id,
        "boot_id": envelope.boot_id,
        "recv_unix_ms": recv_ms,
        "records": parsed["records"],  # as sent: validation would drop unknown keys
        "warnings": warnings(parsed),
        "reply": reply,
        "raw": raw[:MAX_RAW_CHARS],
    }


def rejected(device_id: str, raw: str, error: str, recv_ms: int) -> dict:
    return {
        "kind": "rejected",
        "device_id": device_id,
        "recv_unix_ms": recv_ms,
        "error": error,
        "raw": raw[:MAX_RAW_CHARS],
    }


def rejected_binary(device_id: str, data: bytes, error: str, recv_ms: int) -> dict:
    return rejected(device_id, data[:MAX_BYTES_SHOWN].hex(" "), error, recv_ms)


def link(device_id: str, event: str, recv_ms: int, detail: str | None = None) -> dict:
    return {
        "kind": "link",
        "device_id": device_id[:MAX_NAME_CHARS],
        "recv_unix_ms": recv_ms,
        "event": event,
        "detail": detail,
    }


def stray_http(method: str, path: str, status: int, client: str, recv_ms: int) -> dict:
    """The query string stays out: it can hold a token."""
    return {
        "kind": "http",
        "device_id": client[:MAX_NAME_CHARS],
        "recv_unix_ms": recv_ms,
        "method": method,
        "path": path[:MAX_NAME_CHARS],
        "status": status,
    }
