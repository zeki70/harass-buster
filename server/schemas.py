"""Wire formats defined in docs/DEVICE_PROTOCOL.md (v3; v1 and v2 devices still work)."""

from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

PROTOCOL_VERSION = 3
DEVICE_IDS: tuple[str, ...] = ("A", "B")
MAX_RECORDS_PER_ENVELOPE = 1000
MAX_SERIAL_LINE_BYTES = 256
UINT32_MAX = 2**32 - 1

DeviceId = Literal["A", "B"]


class _Record(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    seq: int = Field(ge=0, le=UINT32_MAX)
    device_ms: int = Field(ge=0, le=UINT32_MAX)


class HelloRecord(_Record):
    type: Literal["hello"]
    fw: str | None = Field(default=None, max_length=32)


class GsrRecord(_Record):
    type: Literal["gsr"]
    adc: int = Field(ge=0, le=4095)


class PpgRecord(_Record):
    type: Literal["ppg"]
    ir: int = Field(ge=0, le=UINT32_MAX)
    red: int | None = Field(default=None, ge=0, le=UINT32_MAX)


class StatusRecord(_Record):
    type: Literal["status"]
    code: str = Field(min_length=1, max_length=64)
    detail: str | None = Field(default=None, max_length=256)


class SignRecord(_Record):
    """Protocol v2 only (the LED plan was withdrawn in v3). Accepted so v2 senders are not rejected, then dropped."""

    type: Literal["sign"]
    source: str = Field(min_length=1, max_length=32, pattern=r"^[a-z0-9_]+$")


SensorRecord = Annotated[
    HelloRecord | GsrRecord | PpgRecord | StatusRecord | SignRecord,
    Field(discriminator="type"),
]


class DeviceEnvelope(BaseModel):
    """Pi -> PC WebSocket message."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    v: Literal[1, 2, 3]
    device_id: DeviceId
    boot_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    pi_received_unix_ms: int | None = Field(default=None, ge=0)
    records: tuple[SensorRecord, ...] = Field(max_length=MAX_RECORDS_PER_ENVELOPE)


class SerialLine(BaseModel):
    """One Arduino -> bridge JSON line: a record plus version and device id."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    v: Literal[1]
    device_id: DeviceId
    record: SensorRecord


_record_adapter: TypeAdapter[SensorRecord] = TypeAdapter(SensorRecord)


class LineParseError(ValueError):
    pass


def parse_serial_line(raw: str | bytes) -> SerialLine | None:
    """Parse one serial line. Returns None for blank/comment lines.

    Raises LineParseError for anything malformed.
    """
    if isinstance(raw, bytes):
        if len(raw) > MAX_SERIAL_LINE_BYTES:
            raise LineParseError(f"line longer than {MAX_SERIAL_LINE_BYTES} bytes")
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise LineParseError("line is not valid UTF-8") from exc
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    if len(line.encode("utf-8")) > MAX_SERIAL_LINE_BYTES:
        raise LineParseError(f"line longer than {MAX_SERIAL_LINE_BYTES} bytes")
    try:
        obj = json.loads(line)
    except json.JSONDecodeError as exc:
        raise LineParseError(f"invalid JSON: {exc.msg}") from exc
    if not isinstance(obj, dict):
        raise LineParseError("line is not a JSON object")
    try:
        return SerialLine(
            v=obj.get("v"),
            device_id=obj.get("device_id"),
            record=_record_adapter.validate_python(obj),
        )
    except ValidationError as exc:
        raise LineParseError(_short_error(exc)) from exc


def parse_envelope(raw: str) -> DeviceEnvelope:
    """Parse a WebSocket text message. Raises ValueError with a short reason."""
    try:
        return DeviceEnvelope.model_validate_json(raw)
    except ValidationError as exc:
        raise ValueError(_short_error(exc)) from exc


def record_to_dict(record: SensorRecord) -> dict:
    return record.model_dump(exclude_none=True)


def _short_error(exc: ValidationError) -> str:
    first = exc.errors()[0]
    loc = ".".join(str(p) for p in first.get("loc", ()))
    return f"{loc}: {first.get('msg', 'invalid')}" if loc else first.get("msg", "invalid")
