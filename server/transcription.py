"""Local speech-to-text. Nothing is sent off this PC."""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .analysis.align import Word

log = logging.getLogger(__name__)

DEFAULT_MODEL = os.environ.get("HARASS_BUSTER_WHISPER_MODEL", "small")
DEFAULT_LANGUAGE = os.environ.get("HARASS_BUSTER_LANGUAGE", "ja")


@dataclass(frozen=True)
class Segment:
    start_s: float
    end_s: float
    text: str


Progress = Callable[[str, float | None], None]  # (stage, fraction 0..1 or None)


class Transcriber(Protocol):
    name: str

    def words(self, wav_path: Path, progress: Progress | None = None) -> list[Word]: ...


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

    def words(self, wav_path: Path, progress: Progress | None = None) -> list[Word]:
        # Decode ourselves: faster-whisper's PyAV path breaks with av>=15 (metadata_errors kwarg).
        if progress:
            progress("文字起こしのモデルを読み込み中", None)
        segments, info = self._load().transcribe(
            load_wav_16k_mono(wav_path),
            language=self._language,
            vad_filter=True,
            beam_size=5,
            word_timestamps=True,
        )
        out: list[Word] = []
        for s in segments:  # a generator: the work happens while iterating, so progress is real
            out.extend(Word(w.start, w.end, w.word) for w in (s.words or []))
            if progress and info.duration:
                progress("文字起こし", min(1.0, s.end / info.duration))
        return out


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

    def words(self, wav_path: Path, progress: Progress | None = None) -> list[Word]:
        if progress:
            progress("文字起こし", 1.0)
        return [Word(s.start_s, s.end_s, s.text) for s in self._segments]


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
