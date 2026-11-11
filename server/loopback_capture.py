"""What the PC is playing (WASAPI loopback) -> 16 kHz mono PCM WAV. Windows only (PyAudioWPatch).

For the video demo: a recording is played on the PC while one person wears the sensors, so the
sound is taken from the PC's output instead of the microphone.

Two things differ from the microphone:
- the output runs at the device's rate (usually 48 kHz stereo), so it is mixed down and resampled;
- Windows may deliver nothing while nothing is playing. The WAV would then be shorter than the
  wall-clock time and drift away from the sensors, so missing time is filled with silence.
"""

from __future__ import annotations

import logging
import threading
import time
import wave
from pathlib import Path

import numpy as np

from .audio_capture import CHANNELS, SAMPLE_RATE, SAMPLE_WIDTH_BYTES, AudioMeta

log = logging.getLogger(__name__)

READ_FRAMES = 1024
FIR_TAPS = 63
GAP_FILL_S = 0.25  # fill with silence when the WAV falls this far behind the wall clock
READ_TIMEOUT_S = 0.2


class Resampler:
    """Streaming mono resampler to 16 kHz: windowed-sinc low-pass, then linear interpolation.
    Keeps state between chunks so there are no clicks at chunk borders."""

    def __init__(self, in_rate: int, out_rate: int = SAMPLE_RATE) -> None:
        if in_rate <= 0 or out_rate <= 0:
            raise ValueError("rates must be positive")
        self.in_rate, self.out_rate = in_rate, out_rate
        self._step = in_rate / out_rate
        cutoff = 0.45 * min(1.0, out_rate / in_rate)  # cycles per input sample
        n = np.arange(FIR_TAPS) - (FIR_TAPS - 1) / 2
        taps = 2 * cutoff * np.sinc(2 * cutoff * n) * np.hamming(FIR_TAPS)
        self._taps = taps / taps.sum()
        self._history = np.zeros(FIR_TAPS - 1)
        self._pos = 0.0  # next output position, in input samples of the filtered stream
        self._tail = np.zeros(0)  # filtered samples not yet consumed

    def process(self, mono: np.ndarray) -> np.ndarray:
        if mono.size == 0:
            return np.zeros(0)
        if self._step == 1.0:
            return mono.astype(float)
        padded = np.concatenate([self._history, mono.astype(float)])
        filtered = np.convolve(padded, self._taps, mode="valid")
        self._history = padded[-(FIR_TAPS - 1):]
        stream = np.concatenate([self._tail, filtered])
        positions = np.arange(self._pos, stream.size - 1, self._step)
        out = np.interp(positions, np.arange(stream.size), stream)
        consumed = int(positions[-1]) if positions.size else 0
        next_pos = (positions[-1] + self._step) if positions.size else self._pos
        self._tail = stream[consumed:]
        self._pos = next_pos - consumed
        return out


def to_mono(raw: bytes, channels: int) -> np.ndarray:
    x = np.frombuffer(raw, dtype=np.int16).astype(float)
    if channels > 1:
        x = x[: x.size - x.size % channels].reshape(-1, channels).mean(axis=1)
    return x


def to_int16_bytes(x: np.ndarray) -> bytes:
    return np.clip(np.round(x), -32768, 32767).astype(np.int16).tobytes()


class LoopbackRecorder:
    """Records the default output device's sound until stop(). Same interface as MicRecorder."""

    def __init__(self, wav_path: Path) -> None:
        self._wav_path = wav_path
        self._frames = 0
        self._start_unix_ms: int | None = None
        self._device_name: str | None = None
        self._error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._pa = None
        self._stream = None
        self._channels = 2
        self._resampler: Resampler | None = None

    def start(self) -> None:
        import pyaudiowpatch as pyaudio  # Windows only; imported lazily so other platforms still load

        self._pa = pyaudio.PyAudio()
        try:
            device = self._pa.get_default_wasapi_loopback()
        except (OSError, LookupError) as exc:
            self._pa.terminate()
            raise RuntimeError(f"PCの再生音を録音できません（WASAPIのループバックが見つからない）: {exc}") from exc
        self._device_name = f"{device['name']}"
        self._channels = int(device["maxInputChannels"]) or 2
        rate = int(device["defaultSampleRate"])
        self._resampler = Resampler(rate)
        self._stream = self._pa.open(
            format=pyaudio.paInt16, channels=self._channels, rate=rate, input=True,
            input_device_index=device["index"], frames_per_buffer=READ_FRAMES,
        )
        self._start_unix_ms = int(time.time() * 1000)
        self._thread = threading.Thread(target=self._loop, name="loopback-writer", daemon=True)
        self._thread.start()
        log.info("recording PC output %s (%d Hz, %d ch) -> %s", self._device_name, rate, self._channels, self._wav_path)

    def _loop(self) -> None:
        try:
            with wave.open(str(self._wav_path), "wb") as wav:
                wav.setnchannels(CHANNELS)
                wav.setsampwidth(SAMPLE_WIDTH_BYTES)
                wav.setframerate(SAMPLE_RATE)
                while not self._stop.is_set():
                    self._fill_gap(wav)
                    if self._stream.get_read_available() < READ_FRAMES:
                        time.sleep(READ_TIMEOUT_S / 4)
                        continue
                    raw = self._stream.read(READ_FRAMES, exception_on_overflow=False)
                    self._write(wav, self._resampler.process(to_mono(raw, self._channels)))
                self._fill_gap(wav, final=True)
        except Exception as exc:  # the session must still stop cleanly and keep what was recorded
            self._error = f"loopback recording failed: {exc}"
            log.exception("loopback writer failed")

    def _write(self, wav, samples: np.ndarray) -> None:
        if samples.size:
            wav.writeframes(to_int16_bytes(samples))
            self._frames += samples.size

    def _fill_gap(self, wav, final: bool = False) -> None:
        """Keep the WAV as long as the wall clock (silence while Windows sends nothing)."""
        expected = int((time.time() * 1000 - self._start_unix_ms) * SAMPLE_RATE / 1000)
        missing = expected - self._frames
        if missing > (0 if final else GAP_FILL_S * SAMPLE_RATE):
            self._write(wav, np.zeros(missing))

    def stop(self) -> AudioMeta:
        stop_ms = int(time.time() * 1000)
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        if self._stream is not None:
            self._stream.stop_stream()
            self._stream.close()
        if self._pa is not None:
            self._pa.terminate()
        return AudioMeta(
            path=self._wav_path.name,
            sample_rate=SAMPLE_RATE,
            start_unix_ms=self._start_unix_ms,
            stop_unix_ms=stop_ms,
            frames=self._frames,
            input_device=f"PCの再生音: {self._device_name}",
            error=self._error,
        )
