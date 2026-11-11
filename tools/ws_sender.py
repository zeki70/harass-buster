"""Batching WebSocket sender with reconnect and a bounded buffer (DEVICE_PROTOCOL §2)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Callable

import websockets

log = logging.getLogger(__name__)

PROTOCOL_VERSION = 3
FLUSH_INTERVAL_S = 0.2
KEEPALIVE_S = 1.0  # a quiet device still needs replies, which carry the LED count
MAX_BATCH = 500
BUFFER_SECONDS = 60
BUFFER_MAX_RECORDS = 60 * BUFFER_SECONDS * 2  # ~60 Hz total, with headroom
RECONNECT_MAX_S = 5.0


class EnvelopeSender:
    def __init__(
        self,
        url: str,
        device_id: str,
        on_reply: Callable[[dict], None] = lambda _reply: None,
        on_lost: Callable[[], None] = lambda: None,
    ) -> None:
        self.url = url
        self.device_id = device_id
        self._on_reply = on_reply
        self._on_lost = on_lost
        self._boot_id: str | None = None
        # (boot_id, record) pairs; oldest dropped first when the PC is unreachable too long
        self._buffer: deque[tuple[str, dict]] = deque(maxlen=BUFFER_MAX_RECORDS)
        self.dropped_while_offline = 0

    def push(self, boot_id: str, record: dict) -> None:
        if len(self._buffer) == self._buffer.maxlen:
            self.dropped_while_offline += 1
        self._buffer.append((boot_id, record))
        self._boot_id = boot_id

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
            except (TimeoutError, OSError, ValueError, websockets.WebSocketException) as exc:
                self._notify(self._on_lost)
                log.warning("[%s] connection problem: %s (retry in %.1fs)", self.device_id, exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, RECONNECT_MAX_S)

    async def _pump(self, ws) -> None:
        last_sent = time.monotonic()
        while True:
            await asyncio.sleep(FLUSH_INTERVAL_S)
            while (taken := self._take_batch()) is not None:
                await self._exchange(ws, *taken)
                last_sent = time.monotonic()
            if self._boot_id is not None and time.monotonic() - last_sent >= KEEPALIVE_S:
                await self._exchange(ws, self._boot_id, [])
                last_sent = time.monotonic()

    async def _exchange(self, ws, boot_id: str, batch: list[dict]) -> None:
        envelope = {
            "v": PROTOCOL_VERSION,
            "device_id": self.device_id,
            "boot_id": boot_id,
            "pi_received_unix_ms": int(time.time() * 1000),
            "records": batch,
        }
        try:
            await ws.send(json.dumps(envelope, separators=(",", ":")))
            reply = json.loads(await ws.recv())
            if not isinstance(reply, dict):
                raise ValueError("reply is not a JSON object")
        except BaseException:
            # put the batch back so it is resent after reconnect
            self._buffer.extendleft((boot_id, r) for r in reversed(batch))
            raise
        if not reply.get("ok"):
            log.error("[%s] server rejected batch: %s", self.device_id, reply.get("error"))
        self._notify(self._on_reply, reply)

    def _notify(self, callback: Callable[..., None], *args: object) -> None:
        """LED trouble must not stop the data: the sensors share this process."""
        try:
            callback(*args)
        except Exception:
            log.exception("[%s] callback failed", self.device_id)
