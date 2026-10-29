"""Batching WebSocket sender with reconnect and a bounded buffer (DEVICE_PROTOCOL §2)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque

import websockets

log = logging.getLogger(__name__)

FLUSH_INTERVAL_S = 0.2
MAX_BATCH = 500
BUFFER_SECONDS = 60
BUFFER_MAX_RECORDS = 60 * BUFFER_SECONDS * 2  # ~60 Hz total, with headroom
RECONNECT_MAX_S = 5.0


class EnvelopeSender:
    def __init__(self, url: str, device_id: str) -> None:
        self.url = url
        self.device_id = device_id
        # (boot_id, record) pairs; oldest dropped first when the PC is unreachable too long
        self._buffer: deque[tuple[str, dict]] = deque(maxlen=BUFFER_MAX_RECORDS)
        self.dropped_while_offline = 0

    def push(self, boot_id: str, record: dict) -> None:
        if len(self._buffer) == self._buffer.maxlen:
            self.dropped_while_offline += 1
        self._buffer.append((boot_id, record))

    def _take_batch(self) -> tuple[str, list[dict]] | None:
        if not self._buffer:
            return None
        boot_id = self._buffer[0][0]
        batch = []
        while self._buffer and len(batch) < MAX_BATCH and self._buffer[0][0] == boot_id:
            batch.append(self._buffer.popleft()[1])
        return boot_id, batch

    async def run(self) -> None:
        backoff = 0.5
        while True:
            try:
                async with websockets.connect(self.url, open_timeout=5) as ws:
                    log.info("[%s] connected to %s", self.device_id, self.url)
                    backoff = 0.5
                    await self._pump(ws)
            except (OSError, websockets.WebSocketException, asyncio.TimeoutError) as exc:
                log.warning("[%s] connection problem: %s (retry in %.1fs)", self.device_id, exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, RECONNECT_MAX_S)

    async def _pump(self, ws) -> None:
        while True:
            await asyncio.sleep(FLUSH_INTERVAL_S)
            while (taken := self._take_batch()) is not None:
                boot_id, batch = taken
                envelope = {
                    "v": 1,
                    "device_id": self.device_id,
                    "boot_id": boot_id,
                    "pi_received_unix_ms": int(time.time() * 1000),
                    "records": batch,
                }
                try:
                    await ws.send(json.dumps(envelope, separators=(",", ":")))
                    reply = json.loads(await ws.recv())
                except BaseException:
                    # put the batch back so it is resent after reconnect
                    self._buffer.extendleft((boot_id, r) for r in reversed(batch))
                    raise
                if not reply.get("ok"):
                    log.error("[%s] server rejected batch: %s", self.device_id, reply.get("error"))
