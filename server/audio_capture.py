"""PC microphone -> 16 kHz mono PCM WAV, with the wall-clock time of the first sample."""

from __future__ import annotations

import logging
import queue
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

log = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
CHANNELS = 1
SAMPLE_WIDTH_BYTES = 2  # int16


@dataclass(frozen=True)
class AudioMeta:
    path: str
    sample_rate: int
    start_unix_ms: int | None
    stop_unix_ms: int | None
    frames: int
    input_device: str | None
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "sample_rate": self.sample_rate,
            "start_unix_ms": self.start_unix_ms,
            "stop_unix_ms": self.stop_unix_ms,
            "frames": self.frames,
            "duration_s": round(self.frames / self.sample_rate, 3),
            "input_device": self.input_device,
            "error": self.error,
        }


class Recorder(Protocol):
    def start(self) -> None: ...
    def stop(self) -> AudioMeta: ...


@runtime_checkable
class LevelSource(Protocol):
    def set_level_listener(self, listener: Callable[[bytes], None]) -> None: ...


class MicRecorder:
    """Records the default (or given) input device until stop()."""

    def __init__(self, wav_path: Path, device: int | str | None = None) -> None:
        self._wav_path = wav_path
        self._device = device
        self._queue: queue.Queue[bytes | None] = queue.Queue()
        self._frames = 0
        self._start_unix_ms: int | None = None
        self._stream = None
        self._writer: threading.Thread | None = None
        self._device_name: str | None = None
        self._error: str | None = None
        self._level_listener: Callable[[bytes], None] | None = None

    def set_level_listener(self, listener: Callable[[bytes], None]) -> None:
        """Called with each audio block from the writer thread, not the realtime callback."""
        self._level_listener = listener

    def start(self) -> None:
        import sounddevice as sd  # imported lazily so tests/servers without audio still load

        self._device_name = str(sd.query_devices(self._device, kind="input")["name"])
        self._writer = threading.Thread(target=self._write_loop, name="wav-writer", daemon=True)
        self._writer.start()
        self._stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=CHANNELS,
            dtype="int16",
            device=self._device,
            callback=self._on_audio,
        )
        self._stream.start()
        log.info("recording from %s -> %s", self._device_name, self._wav_path)

    def _on_audio(self, indata, frames, _time_info, status) -> None:
        if status:
            log.warning("audio input status: %s", status)
        if self._start_unix_ms is None:
            # wall clock of the first sample in this block
            self._start_unix_ms = int(time.time() * 1000 - frames * 1000 / SAMPLE_RATE)
        self._queue.put(bytes(indata))

    def _write_loop(self) -> None:
        try:
            with wave.open(str(self._wav_path), "wb") as wav:
                wav.setnchannels(CHANNELS)
                wav.setsampwidth(SAMPLE_WIDTH_BYTES)
                wav.setframerate(SAMPLE_RATE)
                while (chunk := self._queue.get()) is not None:
                    wav.writeframes(chunk)
                    self._frames += len(chunk) // (SAMPLE_WIDTH_BYTES * CHANNELS)
                    self._notify_level(chunk)
        except OSError as exc:
            self._error = f"wav write failed: {exc}"
            log.exception("wav writer failed")

    def _notify_level(self, chunk: bytes) -> None:
        if self._level_listener is None:
            return
        try:
            self._level_listener(chunk)
        except Exception:  # the LED is optional; the recording must survive it
            log.exception("level listener failed; live voice sign disabled")
            self._level_listener = None

    def stop(self) -> AudioMeta:
        stop_ms = int(time.time() * 1000)
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
        self._queue.put(None)
        if self._writer is not None:
            self._writer.join(timeout=10)
        return AudioMeta(
            path=self._wav_path.name,
            sample_rate=SAMPLE_RATE,
            start_unix_ms=self._start_unix_ms,
            stop_unix_ms=stop_ms,
            frames=self._frames,
            input_device=self._device_name,
            error=self._error,
        )
