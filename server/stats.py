"""Per-device link quality: sample counts, sequence gaps, clock offset, contact flags."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from .schemas import GsrRecord, PpgRecord, SensorRecord, SignRecord, StatusRecord

# Contact heuristics. UNVERIFIED on real hardware: tune after Phase 1.
PPG_FINGER_OFF_IR = 50_000  # SparkFun MAX3010x examples treat IR < 50k as "no finger"
GSR_SATURATION_LOW = 5
GSR_SATURATION_HIGH = 1018  # top of the 0-1023 scale


@dataclass(frozen=True)
class DeviceStats:
    device_id: str
    boot_id: str | None = None
    first_recv_ms: int | None = None
    last_recv_ms: int | None = None
    last_seq: int | None = None
    missing: int = 0
    seq_resets: int = 0
    counts: Mapping[str, int] = field(default_factory=lambda: MappingProxyType({}))
    clock_offset_ms: int | None = None  # min(recv_ms - device_ms) for current boot
    ppg_contact: bool | None = None
    gsr_saturated: bool | None = None
    last_status: str | None = None

    def observe(self, boot_id: str, record: SensorRecord, recv_ms: int) -> DeviceStats:
        new_boot = boot_id != self.boot_id
        missing, resets, last_seq = self.missing, self.seq_resets, self.last_seq
        if new_boot or last_seq is None:
            if self.boot_id is not None and new_boot:
                resets += 1
        elif record.seq > last_seq + 1:
            missing += record.seq - last_seq - 1
        elif record.seq <= last_seq:
            resets += 1
        offset_sample = recv_ms - record.device_ms
        offset = (
            offset_sample
            if new_boot or self.clock_offset_ms is None
            else min(self.clock_offset_ms, offset_sample)
        )
        counts = dict(self.counts)
        if not isinstance(record, SignRecord):  # the status API must not show who signed (spec §7.5)
            counts[record.type] = counts.get(record.type, 0) + 1
        return replace(
            self,
            boot_id=boot_id,
            first_recv_ms=self.first_recv_ms if self.first_recv_ms is not None else recv_ms,
            last_recv_ms=recv_ms,
            last_seq=record.seq,
            missing=missing,
            seq_resets=resets,
            counts=MappingProxyType(counts),
            clock_offset_ms=offset,
            ppg_contact=_ppg_contact(record, self.ppg_contact),
            gsr_saturated=_gsr_saturated(record, self.gsr_saturated),
            last_status=record.code if isinstance(record, StatusRecord) else self.last_status,
        )

    def summary(self, now_ms: int) -> dict:
        elapsed_s = (
            (self.last_recv_ms - self.first_recv_ms) / 1000
            if self.first_recv_ms is not None and self.last_recv_ms is not None
            else 0.0
        )
        received = sum(self.counts.values())
        rates = {
            k: round(v / elapsed_s, 1) if elapsed_s >= 1 else None for k, v in self.counts.items()
        }
        return {
            "device_id": self.device_id,
            "boot_id": self.boot_id,
            "connected_recently": self.last_recv_ms is not None and now_ms - self.last_recv_ms < 3000,
            "last_seen_ms_ago": None if self.last_recv_ms is None else now_ms - self.last_recv_ms,
            "counts": dict(self.counts),
            "rates_hz": rates,
            "missing": self.missing,
            "loss_ratio": round(self.missing / (received + self.missing), 4) if received else None,
            "seq_resets": self.seq_resets,
            "ppg_contact": self.ppg_contact,
            "gsr_saturated": self.gsr_saturated,
            "last_status": self.last_status,
        }


def _ppg_contact(record: SensorRecord, previous: bool | None) -> bool | None:
    if isinstance(record, PpgRecord):
        return record.ir >= PPG_FINGER_OFF_IR
    return previous


def _gsr_saturated(record: SensorRecord, previous: bool | None) -> bool | None:
    if isinstance(record, GsrRecord):
        return record.adc <= GSR_SATURATION_LOW or record.adc >= GSR_SATURATION_HIGH
    return previous
