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


class DiarizationUnavailable(RuntimeError):
    pass


def models_present() -> bool:
    return SEGMENTATION_MODEL.exists() and EMBEDDING_MODEL.exists()


class SherpaDiarizer:
    name = "sherpa-onnx:pyannote-3.0+eres2net"

    def __init__(self, num_speakers: int = NUM_SPEAKERS) -> None:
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
            clustering=sherpa_onnx.FastClusteringConfig(num_clusters=num_speakers),
            min_duration_on=0.3,
            min_duration_off=0.5,
        )
        if not config.validate():
            raise DiarizationUnavailable("invalid sherpa-onnx diarization config")
        self._sd = sherpa_onnx.OfflineSpeakerDiarization(config)

    def diarize(self, audio: np.ndarray) -> list[Turn]:
        if self._sd.sample_rate != 16_000:
            raise DiarizationUnavailable(f"model expects {self._sd.sample_rate} Hz")
        result = self._sd.process(audio.astype(np.float32)).sort_by_start_time()
        return [Turn(r.start, r.end, r.speaker) for r in result]
