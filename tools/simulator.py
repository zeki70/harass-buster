"""Synthetic GSR/PPG devices that speak DEVICE_PROTOCOL v1. Values are fake.

    python -m tools.simulator                      # devices A and B -> localhost
    python -m tools.simulator --devices A --drop 0.02 --reboot-after 60
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import math
import random
import time

from .ws_sender import EnvelopeSender

GSR_HZ = 10
PPG_HZ = 50
EVENT_EVERY_S = 45  # a shared "event"; device B reacts with a delay, A barely does


class FakeDevice:
    def __init__(self, device_id: str, rng: random.Random) -> None:
        self.device_id = device_id
        self.rng = rng
        self.boot_started = time.monotonic()
        self.boot_id = f"{device_id}-{int(time.time() * 1000)}"
        self.seq = 0
        self.bpm = 68 + rng.uniform(-6, 6)
        self.gsr_base = 420 + rng.uniform(-40, 40)
        self.reactivity = 1.0 if device_id == "B" else 0.25

    def millis(self) -> int:
        return int((time.monotonic() - self.boot_started) * 1000)

    def reboot(self) -> None:
        self.__init__(self.device_id, self.rng)

    def _arousal(self, wall_s: float) -> float:
        """0..1 phasic response after each shared event (onset ~2 s, decay ~20 s)."""
        since = wall_s % EVENT_EVERY_S - 2.0
        if since < 0:
            return 0.0
        return self.reactivity * (1 - math.exp(-since / 1.5)) * math.exp(-since / 20)

    def gsr(self, wall_s: float) -> dict:
        drift = 15 * math.sin(wall_s / 90)
        adc = self.gsr_base + drift - 60 * self._arousal(wall_s) + self.rng.gauss(0, 2)
        return self._rec("gsr", adc=int(max(0, min(1023, adc))))

    def ppg(self, wall_s: float) -> dict:
        bpm = self.bpm + 12 * self._arousal(wall_s)
        phase = (wall_s * bpm / 60) % 1.0
        pulse = math.exp(-((phase - 0.15) ** 2) / 0.004) + 0.35 * math.exp(-((phase - 0.45) ** 2) / 0.01)
        ir = 110_000 + 1500 * pulse + 300 * math.sin(wall_s / 7) + self.rng.gauss(0, 40)
        return self._rec("ppg", ir=int(ir), red=int(ir * 0.93))

    def _rec(self, kind: str, **values) -> dict:
        rec = {"type": kind, "seq": self.seq, "device_ms": self.millis(), **values}
        self.seq += 1
        return rec


async def drive(device: FakeDevice, sender: EnvelopeSender, drop: float, reboot_after: float | None) -> None:
    sender.push(device.boot_id, device._rec("hello", fw="sim-0.1"))
    tick = 1 / PPG_HZ
    n = 0
    next_t = time.monotonic()
    started = time.monotonic()
    rebooted = False
    while True:
        wall_s = time.time()
        records = [device.ppg(wall_s)]
        if n % (PPG_HZ // GSR_HZ) == 0:
            records.append(device.gsr(wall_s))
        for rec in records:
            if device.rng.random() >= drop:  # simulate serial loss: seq still advances
                sender.push(device.boot_id, rec)
        n += 1
        if reboot_after and not rebooted and time.monotonic() - started > reboot_after:
            logging.info("[%s] simulated reboot", device.device_id)
            device.reboot()
            sender.push(device.boot_id, device._rec("hello", fw="sim-0.1"))
            rebooted = True
        next_t += tick
        await asyncio.sleep(max(0.0, next_t - time.monotonic()))


async def amain(args: argparse.Namespace) -> None:
    tasks = []
    for i, dev_id in enumerate(args.devices.split(",")):
        url = f"{args.server.rstrip('/')}/ws/device/{dev_id}"
        if args.token:
            url += f"?token={args.token}"
        device = FakeDevice(dev_id, random.Random(args.seed + i))
        sender = EnvelopeSender(url, dev_id)
        tasks += [sender.run(), drive(device, sender, args.drop, args.reboot_after)]
    await asyncio.gather(*tasks)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--server", default="ws://127.0.0.1:8000")
    parser.add_argument("--devices", default="A,B")
    parser.add_argument("--drop", type=float, default=0.0, help="probability of losing each record")
    parser.add_argument("--reboot-after", type=float, default=None, help="seconds until a simulated reboot")
    parser.add_argument("--token", default=None)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
