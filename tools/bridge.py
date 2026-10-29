"""USB serial (Arduino) -> PC server bridge. Reference implementation of DEVICE_PROTOCOL §2.

Runs on the PC during development (Arduino plugged into the PC) or on a Pi Zero.

    python -m tools.bridge --port COM3 --device A
    python -m tools.bridge --port /dev/ttyACM0 --device B --server ws://192.168.0.10:8000
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import threading
import time

import serial  # pyserial

from .ws_sender import EnvelopeSender

log = logging.getLogger("bridge")
BAUD = 115200
MAX_LINE_BYTES = 256
KNOWN_TYPES = {"hello", "gsr", "ppg", "status"}


class LineParseError(ValueError):
    pass


def parse_line(raw: bytes) -> dict | None:
    """Light framing check only; the PC server does full validation.

    Deliberately dependency-free (no pydantic) so it installs on a Pi Zero (ARMv6).
    Returns None for blank/comment lines.
    """
    if len(raw) > MAX_LINE_BYTES:
        raise LineParseError(f"line longer than {MAX_LINE_BYTES} bytes")
    try:
        line = raw.decode("utf-8").strip()
    except UnicodeDecodeError as exc:
        raise LineParseError("not UTF-8") from exc
    if not line or line.startswith("#"):
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError as exc:
        raise LineParseError(f"invalid JSON: {exc.msg}") from exc
    if not isinstance(obj, dict) or obj.get("v") != 1:
        raise LineParseError("not a v1 JSON object")
    if obj.get("type") not in KNOWN_TYPES:
        raise LineParseError(f"unknown type {obj.get('type')!r}")
    if not isinstance(obj.get("seq"), int) or not isinstance(obj.get("device_ms"), int):
        raise LineParseError("seq/device_ms must be integers")
    return obj


class SerialReader:
    """Reads lines in a thread; assigns boot_id and forwards records to the sender."""

    def __init__(self, port: str, device_id: str, sender: EnvelopeSender, loop: asyncio.AbstractEventLoop) -> None:
        self.port = port
        self.device_id = device_id
        self.sender = sender
        self.loop = loop
        self.boot_id = self._new_boot_id()
        self.last_seq: int | None = None
        self.bad_lines = 0

    def _new_boot_id(self) -> str:
        return f"{self.device_id}-{int(time.time() * 1000)}"

    def handle_line(self, raw: bytes) -> None:
        try:
            obj = parse_line(raw)
        except LineParseError as exc:
            self.bad_lines += 1
            log.warning("bad line (%d total): %s | %r", self.bad_lines, exc, raw[:80])
            return
        if obj is None:
            return
        if obj.get("device_id") != self.device_id:
            log.error("Arduino says device_id=%s but bridge is %s; dropping", obj.get("device_id"), self.device_id)
            return
        seq = obj["seq"]
        if obj["type"] == "hello" or (self.last_seq is not None and seq <= self.last_seq):
            if self.last_seq is not None:
                self.boot_id = self._new_boot_id()
                log.info("Arduino restart detected -> boot_id %s", self.boot_id)
        self.last_seq = seq
        record = {k: v for k, v in obj.items() if k not in ("v", "device_id")}
        self.loop.call_soon_threadsafe(self.sender.push, self.boot_id, record)

    def run_forever(self) -> None:
        while True:
            try:
                with serial.Serial(self.port, BAUD, timeout=1) as ser:
                    log.info("opened %s @ %d", self.port, BAUD)
                    while True:
                        line = ser.readline()
                        if line:
                            self.handle_line(line)
            except serial.SerialException as exc:
                log.warning("serial error on %s: %s (retry in 2s)", self.port, exc)
                time.sleep(2)


async def amain(args: argparse.Namespace) -> None:
    url = f"{args.server.rstrip('/')}/ws/device/{args.device}"
    if args.token:
        url += f"?token={args.token}"
    sender = EnvelopeSender(url, args.device)
    reader = SerialReader(args.port, args.device, sender, asyncio.get_running_loop())
    threading.Thread(target=reader.run_forever, name="serial", daemon=True).start()
    await sender.run()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", required=True, help="e.g. COM3 or /dev/ttyACM0")
    parser.add_argument("--device", required=True, choices=["A", "B"])
    parser.add_argument("--server", default="ws://127.0.0.1:8000")
    parser.add_argument("--token", default=None)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    try:
        asyncio.run(amain(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
