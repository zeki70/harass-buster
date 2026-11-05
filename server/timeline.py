"""Map stored sensor rows onto the session clock (DEVICE_PROTOCOL §7)."""

from __future__ import annotations

from collections.abc import Iterable

DEFAULT_MAX_POINTS = 6000


def boot_offsets(rows: Iterable[dict]) -> dict[str, int]:
    """Per boot_id: min(recv_unix_ms - device_ms), i.e. the least-delayed sample."""
    offsets: dict[str, int] = {}
    for r in rows:
        sample = r["recv_unix_ms"] - r["device_ms"]
        boot = r["boot_id"]
        offsets[boot] = sample if boot not in offsets else min(offsets[boot], sample)
    return offsets


def device_series(rows: list[dict], session_start_ms: int, max_points: int = DEFAULT_MAX_POINTS) -> dict:
    """Return {'gsr': {t, adc}, 'ppg': {t, ir}, 'status': [...]} with t in session ms."""
    offsets = boot_offsets(rows)

    def t_of(r: dict) -> int:
        return r["device_ms"] + offsets[r["boot_id"]] - session_start_ms

    gsr = sorted((t_of(r), r["adc"]) for r in rows if r["type"] == "gsr")
    ppg = sorted((t_of(r), r["ir"]) for r in rows if r["type"] == "ppg")
    status = [{"t": t_of(r), "code": r["code"]} for r in rows if r["type"] == "status"]
    return {
        "gsr": _columns(_decimate(gsr, max_points), "adc"),
        "ppg": _columns(_decimate(ppg, max_points), "ir"),
        "status": status,
        "boots": len(offsets),
    }


def _decimate(points: list[tuple[int, int]], max_points: int) -> list[tuple[int, int]]:
    if len(points) <= max_points:
        return points
    step = len(points) / max_points
    return [points[int(i * step)] for i in range(max_points)]


def _columns(points: list[tuple[int, int]], value_key: str) -> dict:
    return {"t": [p[0] for p in points], value_key: [p[1] for p in points]}
