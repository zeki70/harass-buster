"""Local speech-to-text. Nothing is sent off this PC."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)

DEFAULT_MODEL = os.environ.get("RESPEAK_WHISPER_MODEL", "small")
DEFAULT_LANGUAGE = os.environ.get("RESPEAK_LANGUAGE", "ja")


@dataclass(frozen=True)
class Segment:
    start_s: float
    end_s: float
    text: str


class Transcriber(Protocol):
    name: str

    def transcribe(self, wav_path: Path) -> list[Segment]: ...


class WhisperTranscriber:
    """faster-whisper on CPU (int8). The model is downloaded on first use."""

    def __init__(self, model_size: str = DEFAULT_MODEL, language: str = DEFAULT_LANGUAGE) -> None:
        self.name = f"faster-whisper:{model_size}"
        self._model_size = model_size
        self._language = language
        self._model = None

    def _load(self):
        if self._model is None:
            from faster_whisper import WhisperModel

            log.info("loading whisper model %s", self._model_size)
            self._model = WhisperModel(self._model_size, device="cpu", compute_type="int8")
        return self._model

    def transcribe(self, wav_path: Path) -> list[Segment]:
        # Decode ourselves: faster-whisper's PyAV path breaks with av>=15 (metadata_errors kwarg).
        segments, _info = self._load().transcribe(
            load_wav_16k_mono(wav_path), language=self._language, vad_filter=True, beam_size=5
        )
        return [Segment(s.start, s.end, s.text.strip()) for s in segments if s.text.strip()]


def load_wav_16k_mono(wav_path: Path):
    """Read the int16 mono 16 kHz WAV written by audio_capture as float32 in [-1, 1]."""
    import wave

    import numpy as np

    with wave.open(str(wav_path), "rb") as wav:
        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16_000, 1, 2):
            raise ValueError("expected 16 kHz mono int16 WAV")
        pcm = wav.readframes(wav.getnframes())
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


class StaticTranscriber:
    """Returns fixed segments. For tests and demos without a microphone."""

    def __init__(self, segments: list[Segment], name: str = "static") -> None:
        self.name = name
        self._segments = list(segments)

    def transcribe(self, wav_path: Path) -> list[Segment]:
        return list(self._segments)


def to_transcript(segments: list[Segment], audio_offset_ms: int, engine: str) -> dict:
    """Convert audio-relative segments to session-relative ms. Speakers start unassigned."""
    return {
        "engine": engine,
        "audio_offset_ms": audio_offset_ms,
        "segments": [
            {
                "id": i,
                "start_ms": audio_offset_ms + round(s.start_s * 1000),
                "end_ms": audio_offset_ms + round(s.end_s * 1000),
                "text": s.text,
                "speaker": None,
            }
            for i, s in enumerate(segments)
        ],
    }


def with_speaker(transcript: dict, segment_id: int, speaker: str | None) -> dict:
    """Return a copy of transcript with one segment's speaker replaced."""
    segments = transcript["segments"]
    if not any(s["id"] == segment_id for s in segments):
        raise KeyError(segment_id)
    return {
        **transcript,
        "segments": [
            {**s, "speaker": speaker} if s["id"] == segment_id else s for s in segments
        ],
    }
