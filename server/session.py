"""Session lifecycle: one PC-managed session ties two devices and one recording together."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from .audio_capture import LevelSource, Recorder
from .live.controller import LiveController
from .live.detectors import block_dbfs
from .schemas import DEVICE_IDS, PROTOCOL_VERSION, DeviceEnvelope, GsrRecord, SignRecord, record_to_dict
from .stats import DeviceStats
from .storage import SessionStore, validate_session_id

log = logging.getLogger(__name__)

RecorderFactory = Callable[[Path], Recorder]


def now_ms() -> int:
    return int(time.time() * 1000)


class SessionError(RuntimeError):
    pass


@dataclass(frozen=True)
class ActiveSession:
    session_id: str
    start_unix_ms: int
    store: SessionStore
    recorder: Recorder | None
    live: LiveController


class SessionManager:
    def __init__(self, data_root: Path, recorder_factory: RecorderFactory | None) -> None:
        self.data_root = data_root
        self._recorder_factory = recorder_factory
        self._lock = threading.Lock()
        self._active: ActiveSession | None = None
        self._stats: dict[str, DeviceStats] = {d: DeviceStats(d) for d in DEVICE_IDS}

    @property
    def active(self) -> ActiveSession | None:
        return self._active

    def start(
        self,
        session_id: str | None,
        record_audio: bool,
        note: str | None,
        body_led_people: Iterable[str] = (),
    ) -> ActiveSession:
        with self._lock:
            if self._active is not None:
                raise SessionError(f"session {self._active.session_id} is already running")
            sid = validate_session_id(session_id or time.strftime("s%Y%m%d-%H%M%S"))
            store = SessionStore(self.data_root, sid)
            try:
                store.create()
            except FileExistsError as exc:
                raise SessionError(f"session {sid} already exists") from exc
            opted_in = tuple(body_led_people)
            live = LiveController(opted_in, store.append_live_signal)
            recorder = None
            if record_audio:
                if self._recorder_factory is None:
                    raise SessionError("audio recording is disabled on this server")
                recorder = self._recorder_factory(store.dir / "audio.wav")
                if isinstance(recorder, LevelSource):
                    recorder.set_level_listener(lambda chunk: live.observe_level(block_dbfs(chunk), now_ms()))
                recorder.start()
            start = now_ms()
            store.write_json(
                "manifest.json",
                {
                    "session_id": sid,
                    "protocol_version": PROTOCOL_VERSION,
                    "start_unix_ms": start,
                    "stop_unix_ms": None,
                    "record_audio": record_audio,
                    "consent_confirmed": True,
                    "note": note,
                    "live": {"body_opt_in_at_start": {d: d in opted_in for d in DEVICE_IDS}},
                },
            )
            self._stats = {d: DeviceStats(d) for d in DEVICE_IDS}
            self._active = ActiveSession(sid, start, store, recorder, live)
            log.info("session %s started (audio=%s)", sid, record_audio)
            return self._active

    def mark_baseline_end(self) -> dict:
        """The resting stretch (sensors on, nobody talking) ends now; the conversation starts."""
        with self._lock:
            active = self._active
            if active is None:
                raise SessionError("no session is running")
            end = now_ms() - active.start_unix_ms
            baseline = {"start_ms": 0, "end_ms": end}
            manifest = active.store.read_json("manifest.json") or {}
            active.store.write_json("manifest.json", {**manifest, "baseline": baseline})
            return baseline

    def stop(self) -> dict:
        with self._lock:
            active = self._active
            if active is None:
                raise SessionError("no session is running")
            self._active = None
        audio = active.recorder.stop().to_dict() if active.recorder else None
        active.store.close()
        stop = now_ms()
        manifest = {
            **(active.store.read_json("manifest.json") or {}),
            "stop_unix_ms": stop,
            "audio": audio,
            "devices": {d: s.summary(stop) for d, s in self._stats.items()},
        }
        active.store.write_json("manifest.json", manifest)
        log.info("session %s stopped", active.session_id)
        return manifest

    def ingest(self, envelope: DeviceEnvelope, recv_ms: int) -> list[dict]:
        """Update link stats, persist if a session is running, return rows for live view."""
        stats = self._stats[envelope.device_id]
        rows = []
        for record in envelope.records:
            stats = stats.observe(envelope.boot_id, record, recv_ms)
            if isinstance(record, SignRecord):  # kept only in live_signals.jsonl (spec §7.5)
                continue
            rows.append(
                {
                    "recv_unix_ms": recv_ms,
                    "boot_id": envelope.boot_id,
                    "pi_received_unix_ms": envelope.pi_received_unix_ms,
                    **record_to_dict(record),
                }
            )
        self._stats = {**self._stats, envelope.device_id: stats}
        active = self._active
        if active is not None:
            active.store.append_sensor(envelope.device_id, rows)
            self._feed_live(active.live, envelope, stats, recv_ms)
        return rows

    @staticmethod
    def _feed_live(live: LiveController, envelope: DeviceEnvelope, stats: DeviceStats, recv_ms: int) -> None:
        offset = stats.clock_offset_ms or 0
        for record in envelope.records:
            if isinstance(record, GsrRecord):
                age_ms = recv_ms - (record.device_ms + offset)
                live.observe_gsr(envelope.device_id, envelope.boot_id, record.adc, age_ms, recv_ms)
            elif isinstance(record, SignRecord):
                age_ms = recv_ms - (record.device_ms + offset)
                live.observe_sign(envelope.device_id, record.source, age_ms, recv_ms)

    def _require_live(self) -> LiveController:
        active = self._active
        if active is None:
            raise SessionError("no session is running")
        return active.live

    def press_button(self, person: str) -> dict:
        t = now_ms()
        live = self._require_live()
        live.press_button(person, t)
        return live.public_state(t)

    def set_body_opt_in(self, person: str, enabled: bool) -> dict:
        t = now_ms()
        live = self._require_live()
        live.set_body_opt_in(person, enabled, t)
        return live.public_state(t)

    def status(self) -> dict:
        t = now_ms()
        active = self._active
        return {
            "now_unix_ms": t,
            "session": None
            if active is None
            else {
                "session_id": active.session_id,
                "start_unix_ms": active.start_unix_ms,
                "elapsed_ms": t - active.start_unix_ms,
                "recording_audio": active.recorder is not None,
            },
            "devices": {d: s.summary(t) for d, s in self._stats.items()},
            "live": None if active is None else active.live.public_state(t),
        }

    def led_for(self, device_id: str) -> int:
        """LEDs to light on this device. Only the count, as for everyone else."""
        active = self._active
        return 0 if active is None else active.live.public_state(now_ms())["led"][device_id]

    def clock_offset(self, device_id: str) -> int | None:
        return self._stats[device_id].clock_offset_ms
