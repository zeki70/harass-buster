"""Session audio -> speaker-attributed transcript with loudness -> rubric judgement."""

from __future__ import annotations

import logging
from typing import Protocol

from ..schemas import DEVICE_IDS
from ..storage import SessionStore
from ..timeline import device_series
from ..transcription import Transcriber, load_wav_16k_mono
from .align import Turn, build_utterances, cluster_to_label
from .classifier import Classifier, to_analysis
from .fusion import fuse
from .physiology import coverage, person_physiology
from .prosody import (
    LOUD_DB_ABOVE_OWN_MEDIAN,
    frame_dbfs,
    relative_loudness,
    utterance_level,
)

log = logging.getLogger(__name__)

DEFAULT_ROLES = {"A": "上司役（優越的な立場）", "B": "部下役"}


class Diarizer(Protocol):
    name: str

    def diarize(self, audio) -> list[Turn]: ...


class AnalysisError(RuntimeError):
    pass


def audio_offset_ms(store: SessionStore) -> int:
    manifest = store.read_json("manifest.json") or {}
    audio = manifest.get("audio") or {}
    if not (store.dir / "audio.wav").exists() or audio.get("start_unix_ms") is None:
        raise AnalysisError("this session has no usable audio")
    return audio["start_unix_ms"] - manifest["start_unix_ms"]


def transcribe_session(store: SessionStore, transcriber: Transcriber, diarizer: Diarizer | None) -> dict:
    offset = audio_offset_ms(store)
    wav = store.dir / "audio.wav"
    audio = load_wav_16k_mono(wav)
    words = transcriber.words(wav)
    turns: list[Turn] = []
    diarization = {"engine": None, "error": "disabled"}
    if diarizer is not None:
        try:
            turns = diarizer.diarize(audio)
            diarization = {"engine": diarizer.name, "turns": len(turns), "error": None}
        except Exception as exc:  # diarization is optional: keep the transcript usable
            log.exception("diarization failed")
            diarization = {"engine": diarizer.name, "error": str(exc)}
    utterances = build_utterances(words, turns)
    labels = cluster_to_label(utterances)
    speakers = [labels.get(u.cluster) if u.cluster is not None else None for u in utterances]
    db = frame_dbfs(audio)
    levels = [utterance_level(db, u.start_s, u.end_s) for u in utterances]
    loud = relative_loudness(levels, speakers)
    transcript = {
        "version": 2,
        "engine": transcriber.name,
        "diarization": diarization,
        "audio_offset_ms": offset,
        "loud_threshold_db": LOUD_DB_ABOVE_OWN_MEDIAN,
        "segments": [
            {
                "id": i,
                "start_ms": offset + round(u.start_s * 1000),
                "end_ms": offset + round(u.end_s * 1000),
                "text": u.text,
                "speaker": spk,
                "speaker_source": "auto" if spk else None,
                "cluster": u.cluster,
                "overlap": u.overlap,
                "level_dbfs": None if lvl is None else round(lvl, 1),
                "loud_db": ld,
            }
            for i, (u, spk, lvl, ld) in enumerate(zip(utterances, speakers, levels, loud))
        ],
    }
    store.write_json("transcript.json", transcript)
    return transcript


def classify_session(store: SessionStore, classifier: Classifier, roles: dict[str, str] | None = None) -> dict:
    transcript = store.read_json("transcript.json")
    if not transcript or not transcript.get("segments"):
        raise AnalysisError("transcribe first")
    segments = transcript["segments"]
    manifest_roles = (store.read_json("manifest.json") or {}).get("roles")
    judgement = classifier.classify(segments, roles or manifest_roles or DEFAULT_ROLES)
    analysis = to_analysis(judgement, segments, classifier.name)
    store.write_json("analysis.json", analysis)
    return analysis


FULL_RESOLUTION = 10**9
# The resting stretch is meant to be the first 1-3 minutes. A much longer one means the button was
# pressed late (2026-11-05: at 795 s of 859 s), and would make the whole talk the "usual" level.
REST_MIN_MS = 30_000
REST_MAX_MS = 300_000


def usable_rest(baseline: dict | None) -> tuple[int, int] | None:
    if not baseline:
        return None
    start, end = baseline.get("start_ms", 0), baseline.get("end_ms")
    if end is None or not REST_MIN_MS <= end - start <= REST_MAX_MS:
        return None
    return start, end


def fuse_session(store: SessionStore) -> dict:
    """Listener physiology x AI level -> candidates.json. Works without AI or without sensors."""
    manifest = store.read_json("manifest.json") or {}
    transcript = store.read_json("transcript.json")
    if not transcript or not transcript.get("segments"):
        raise AnalysisError("transcribe first")
    start = manifest["start_unix_ms"]
    rest_ms = usable_rest(manifest.get("baseline"))
    reactions, cov, states = {}, {}, {}
    for person in DEVICE_IDS:
        series = device_series(list(store.iter_sensor(person)), start, FULL_RESOLUTION)
        cov[person] = coverage(series)
        reactions[person] = []
        if cov[person]["usable"]:
            phys = person_physiology(person, series, rest_ms)
            reactions[person] = list(phys.reactions)
            states[person] = phys.state
    result = fuse(transcript["segments"], store.read_json("analysis.json"), reactions, cov, states)
    store.write_json("candidates.json", result)
    return result
