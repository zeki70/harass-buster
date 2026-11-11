"""Raspberry Pi node: ADS1115 (GSR) + MAX30102 (PPG) -> PC server over Wi-Fi.

Speaks DEVICE_PROTOCOL §2.
UNVERIFIED on real hardware. Either sensor may be absent; the other one keeps running.

    python3 -m tools.pi_node --device A --server ws://192.168.0.10:8000
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import time
from collections.abc import Callable

from .i2c_sensors import (
    ADS1115_ADDR,
    MAX30102_ADDR,
    Ads1115,
    Bus,
    LinuxI2c,
    Max30102,
    SensorMissing,
    raw_to_counts,
)

log = logging.getLogger("pi_node")

FW_VERSION = "pi-0.3.0"
PPG_POLL_MS = 20
PPG_SAMPLE_MS = 20  # 50 Hz
GSR_PERIOD_MS = 100  # 10 Hz
RETRY_MS = 5000
DEFAULT_VDD = 3.3
UINT32_MASK = 0xFFFFFFFF
LOOP_OVERRUN_MS = 200


class SensorNode:
    """Turns sensor readings into protocol records. Driven by tick(); no clock or I/O of its own."""

    def __init__(
        self,
        open_gsr: Callable[[], Ads1115],
        open_ppg: Callable[[], Max30102],
        vdd: float,
        emit: Callable[[dict], None],
    ) -> None:
        self._open_gsr = open_gsr
        self._open_ppg = open_ppg
        self._vdd = vdd
        self._emit = emit
        self._seq = 0
        self._gsr: Ads1115 | None = None
        self._ppg: Max30102 | None = None
        self._gsr_retry_ms = 0
        self._ppg_retry_ms = 0
        self._gsr_due_ms: int | None = None
        self._pending_gsr_ms: int | None = None
        self._reported: set[str] = set()
        self._record("hello", 0, fw=FW_VERSION)

    def _record(self, kind: str, device_ms: int, **values) -> None:
        self._emit({"type": kind, "seq": self._seq, "device_ms": device_ms & UINT32_MASK, **values})
        self._seq = (self._seq + 1) & UINT32_MASK

    def _status_once(self, code: str, now_ms: int, detail: str | None = None) -> None:
        """Reports a lasting problem once, until the sensor works again."""
        if code in self._reported:
            return
        self._reported = self._reported | {code}
        values = {"code": code} if detail is None else {"code": code, "detail": detail[:256]}
        self._record("status", now_ms, **values)

    def _clear_status(self, *codes: str) -> None:
        self._reported = self._reported - set(codes)

    def tick(self, now_ms: int) -> None:
        self._tick_gsr(now_ms)
        self._tick_ppg(now_ms)

    def _tick_gsr(self, now_ms: int) -> None:
        if self._gsr is None and not self._connect_gsr(now_ms):
            return
        try:
            if self._pending_gsr_ms is not None:
                raw = self._gsr.read_result()
                self._record("gsr", self._pending_gsr_ms, adc=raw_to_counts(raw, self._vdd))
                self._pending_gsr_ms = None
                self._clear_status("ads1115_io_error")
            if self._gsr_due_ms is None or now_ms >= self._gsr_due_ms:
                self._gsr.start_conversion()  # the result is read on a later tick, so nothing sleeps
                self._pending_gsr_ms = now_ms
                due = now_ms if self._gsr_due_ms is None else self._gsr_due_ms
                self._gsr_due_ms = max(due + GSR_PERIOD_MS, now_ms)
        except OSError as exc:
            self._status_once("ads1115_io_error", now_ms, str(exc))
            self._gsr = None
            self._pending_gsr_ms = None
            self._gsr_retry_ms = now_ms + RETRY_MS

    def _connect_gsr(self, now_ms: int) -> bool:
        if now_ms < self._gsr_retry_ms:
            return False
        try:
            self._gsr = self._open_gsr()
        except (OSError, SensorMissing) as exc:
            self._status_once("ads1115_not_found", now_ms, str(exc))
            self._gsr_retry_ms = now_ms + RETRY_MS
            return False
        self._clear_status("ads1115_not_found")
        return True

    def _tick_ppg(self, now_ms: int) -> None:
        if self._ppg is None and not self._connect_ppg(now_ms):
            return
        try:
            samples, overflow = self._ppg.read_samples()
        except (OSError, ValueError) as exc:
            self._status_once("max30102_io_error", now_ms, str(exc))
            self._ppg = None
            self._ppg_retry_ms = now_ms + RETRY_MS
            return
        self._clear_status("max30102_io_error")
        if overflow:
            self._record("status", now_ms, code="max30102_fifo_overflow", detail=str(overflow))
        for i, (red, ir) in enumerate(samples):
            sample_ms = max(0, now_ms - (len(samples) - 1 - i) * PPG_SAMPLE_MS)
            self._record("ppg", sample_ms, ir=ir, red=red)

    def _connect_ppg(self, now_ms: int) -> bool:
        if now_ms < self._ppg_retry_ms:
            return False
        try:
            self._ppg = self._open_ppg()
        except (OSError, SensorMissing) as exc:
            self._status_once("max30102_not_found", now_ms, str(exc))
            self._ppg_retry_ms = now_ms + RETRY_MS
            return False
        self._clear_status("max30102_not_found")
        return True


def sensor_openers(
    open_bus: Callable[[int], Bus] = LinuxI2c,
) -> tuple[Callable[[], Ads1115], Callable[[], Max30102]]:
    """Each bus handle opens on first success and is reused, so retries cannot leak handles.

    Opening happens here rather than at startup so that a failure stays with that one sensor.
    """
    buses: dict[int, Bus] = {}

    def bus_for(address: int) -> Bus:
        if address not in buses:
            buses[address] = open_bus(address)
        return buses[address]

    def open_ads() -> Ads1115:
        driver = Ads1115(bus_for(ADS1115_ADDR))
        driver.probe()
        return driver

    def open_max() -> Max30102:
        driver = Max30102(bus_for(MAX30102_ADDR))
        driver.configure()
        return driver

    return open_ads, open_max


async def sample_forever(node: SensorNode, started: float) -> None:
    next_t = started
    while True:
        now = time.monotonic()
        late_ms = (now - next_t) * 1000
        if late_ms > LOOP_OVERRUN_MS:
            log.warning("sampling loop is %.0f ms late", late_ms)
            next_t = now
        now_ms = int((now - started) * 1000)
        node.tick(now_ms)
        next_t += PPG_POLL_MS / 1000
        await asyncio.sleep(max(0.0, next_t - time.monotonic()))


async def amain(args: argparse.Namespace) -> None:
    from .ws_sender import (
        EnvelopeSender,  # needs the websockets package, which only the Pi run uses
    )

    url = f"{args.server.rstrip('/')}/ws/device/{args.device}"
    token = args.token or os.environ.get("HARASS_BUSTER_DEVICE_TOKEN")
    if token:
        url += f"?token={token}"
    started = time.monotonic()

    sender = EnvelopeSender(url, args.device)
    boot_id = f"{args.device}-{int(time.time() * 1000)}"
    open_ads, open_max = sensor_openers()
    node = SensorNode(open_ads, open_max, args.vdd, lambda record: sender.push(boot_id, record))
    await asyncio.gather(sender.run(), sample_forever(node, started))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--device", required=True, choices=["A", "B"])
    parser.add_argument("--server", required=True, help="e.g. ws://192.168.0.10:8000")
    parser.add_argument("--token", default=None, help="or set HARASS_BUSTER_DEVICE_TOKEN")
    parser.add_argument("--vdd", type=float, default=DEFAULT_VDD, help="supply voltage of the GSR sensor")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
