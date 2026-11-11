"""Local speaker diarization with sherpa-onnx (pyannote segmentation + speaker embedding).

Models live in models/ (git-ignored). See README "話者分離モデル".
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import numpy as np

from .align import Turn

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
MODELS_DIR = Path(os.environ.get("HARASS_BUSTER_MODELS_DIR", ROOT / "models"))
SEGMENTATION_MODEL = MODELS_DIR / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
EMBEDDING_MODEL = MODELS_DIR / "3dspeaker_eres2net_base_16k.onnx"
NUM_SPEAKERS = 2
# Video demo: with num_clusters=2 the 2026-11-11 recording came out as one voice. Clustering by
# distance (this threshold) found a main voice (57 s) and others (25 s). UNVERIFIED beyond that recording.
VIDEO_THRESHOLD = 0.9


class DiarizationUnavailable(RuntimeError):
    pass


def models_present() -> bool:
    return SEGMENTATION_MODEL.exists() and EMBEDDING_MODEL.exists()


class SherpaDiarizer:
    name = "sherpa-onnx:pyannote-3.0+eres2net"

    def __init__(self, num_speakers: int = NUM_SPEAKERS, threshold: float | None = None) -> None:
        """threshold: cluster by distance instead of a fixed count, then merge into main voice vs the rest."""
        if not models_present():
            raise DiarizationUnavailable(
                f"diarization models missing in {MODELS_DIR} (see README '話者分離モデル')"
            )
        import sherpa_onnx

        config = sherpa_onnx.OfflineSpeakerDiarizationConfig(
            segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                    model=str(SEGMENTATION_MODEL)
                ),
            ),
            embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(EMBEDDING_MODEL)),
            clustering=sherpa_onnx.FastClusteringConfig(num_clusters=num_speakers)
            if threshold is None
            else sherpa_onnx.FastClusteringConfig(num_clusters=-1, threshold=threshold),
            min_duration_on=0.3,
            min_duration_off=0.5,
        )
        if not config.validate():
            raise DiarizationUnavailable("invalid sherpa-onnx diarization config")
        self._sd = sherpa_onnx.OfflineSpeakerDiarization(config)
        self._merge_to_two = threshold is not None
        self._video: SherpaDiarizer | None = None

    def video_variant(self) -> SherpaDiarizer:
        """For recordings played from a video: separates voices more readily (built once, on first use)."""
        if self._video is None:
            self._video = SherpaDiarizer(threshold=VIDEO_THRESHOLD)
        return self._video

    def diarize(self, audio: np.ndarray) -> list[Turn]:
        if self._sd.sample_rate != 16_000:
            raise DiarizationUnavailable(f"model expects {self._sd.sample_rate} Hz")
        result = self._sd.process(audio.astype(np.float32)).sort_by_start_time()
        turns = [Turn(r.start, r.end, r.speaker) for r in result]
        return merge_to_main_and_rest(turns) if self._merge_to_two else turns


def merge_to_main_and_rest(turns: list[Turn]) -> list[Turn]:
    """Cluster with the most speech -> 0, every other cluster -> 1."""
    totals: dict[int, float] = {}
    for t in turns:
        totals[t.speaker] = totals.get(t.speaker, 0.0) + t.end_s - t.start_s
    if not totals:
        return turns
    main = max(totals, key=totals.get)
    return [Turn(t.start_s, t.end_s, 0 if t.speaker == main else 1) for t in turns]
