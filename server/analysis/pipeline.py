"""Session audio -> speaker-attributed transcript with loudness -> rubric judgement."""

from __future__ import annotations

import logging
from typing import Protocol

import numpy as np

from ..schemas import DEVICE_IDS
from ..storage import SessionStore
from ..timeline import device_series
from ..transcription import Progress, Transcriber, load_wav_16k_mono
from .align import Turn, build_utterances, cluster_to_label
from .body_summary import gaps, gsr_trend, hr_series, summarize
from .classifier import Classifier, to_analysis
from .fusion import fuse
from .physiology import GSR_HZ, coverage, gsr_signal, person_physiology, pulse_rate
from .prosody import (
    LOUD_DB_ABOVE_OWN_MEDIAN,
    frame_dbfs,
    relative_loudness,
    utterance_level,
)
from .sentences import guess_speaker, split_sentences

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


def video_speakers(speakers: list[str | None], durations: list[float], wearer: str) -> list[str]:
    """Video demo: the wearer only watches, so every voice in the recording is from the video.
    One voice -> all of it is the other side ("する側"). Two voices -> the one speaking longer is
    "する側" and the other is put on the wearer's side ("される側"). The operator can swap them."""
    other = next(d for d in DEVICE_IDS if d != wearer)
    totals: dict[str, float] = {}
    for spk, dur in zip(speakers, durations):
        if spk is not None:
            totals[spk] = totals.get(spk, 0.0) + dur
    if len(totals) < 2:
        return [other] * len(speakers)
    main = max(totals, key=totals.get)
    return [other if spk == main or spk is None else wearer for spk in speakers]


def transcribe_session(
    store: SessionStore, transcriber: Transcriber, diarizer: Diarizer | None, progress: Progress | None = None
) -> dict:
    offset = audio_offset_ms(store)
    wav = store.dir / "audio.wav"
    audio = load_wav_16k_mono(wav)
    words = transcriber.words(wav, progress)
    wearer = (store.read_json("manifest.json") or {}).get("wearer")
    video = wearer is not None
    if video and diarizer is not None and hasattr(diarizer, "video_variant"):
        diarizer = diarizer.video_variant()
    if progress and diarizer is not None:
        progress("話者分離", None)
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
    if video:
        speakers = video_speakers(speakers, [u.end_s - u.start_s for u in utterances], wearer)
    db = frame_dbfs(audio)
    levels = [utterance_level(db, u.start_s, u.end_s) for u in utterances]
    loud = relative_loudness(levels, speakers)
    transcript = {
        "version": 2,
        "engine": transcriber.name,
        "diarization": diarization,
        "audio_offset_ms": offset,
        "loud_threshold_db": LOUD_DB_ABOVE_OWN_MEDIAN,
        # word times, so the AI step can re-cut into sentences without transcribing again
        "words": [[offset + round(w.start_s * 1000), offset + round(w.end_s * 1000), w.text] for w in words],
        "segments": [
            {
                "id": i,
                "start_ms": offset + round(u.start_s * 1000),
                "end_ms": offset + round(u.end_s * 1000),
                "text": u.text,
                "speaker": spk,
                "speaker_source": ("auto_video" if video else "auto") if spk else None,
                "cluster": u.cluster,
                "overlap": u.overlap,
                "level_dbfs": None if lvl is None else round(lvl, 1),
                "loud_db": ld,
            }
            for i, (u, spk, lvl, ld) in enumerate(zip(utterances, speakers, levels, loud))
        ],
    }
    store.write_json("transcript.json", transcript)
    stale = store.dir / "analysis.json"
    if stale.exists():  # segment ids may have changed: an old AI judgement would sit on the wrong lines
        stale.replace(store.dir / "analysis.stale.json")
    return transcript


def _speaker_note(manifest: dict) -> str:
    wearer = manifest.get("wearer")
    if wearer is None:
        return ""
    other = next(d for d in DEVICE_IDS if d != wearer)
    return (
        f"これは動画の音声です。{other} は強い言い方をしている側、{wearer} は言われている側の声です。"
        "センサーを着けて見ている人自身の声は入っていません。"
    )


def classify_with_speakers(store: SessionStore, classifier: Classifier, progress: Progress | None = None) -> dict:
    """One AI call: re-cut into sentences (word times kept), then the AI gives each sentence its speaker
    and its level. Local speaker separation is passed only as a guess. Used by the one-button analysis;
    the separate ② keeps speakers as they are, so manual fixes are not overwritten."""
    transcript = store.read_json("transcript.json") or {}
    words = transcript.get("words")
    if not words or not transcript.get("segments"):
        return classify_session(store, classifier)
    manifest = store.read_json("manifest.json") or {}
    roles = manifest.get("roles") or DEFAULT_ROLES
    offset = transcript.get("audio_offset_ms", 0)
    db = frame_dbfs(load_wav_16k_mono(store.dir / "audio.wav"))
    segments = [
        {
            "id": i,
            **sent,
            "speaker": guess_speaker(sent, transcript["segments"]),
            "speaker_source": "auto",
            "cluster": None,
            "overlap": False,
            "level_dbfs": None if (lv := utterance_level(
                db, (sent["start_ms"] - offset) / 1000, (sent["end_ms"] - offset) / 1000)) is None else round(lv, 1),
        }
        for i, sent in enumerate(split_sentences(words))
    ]
    if progress:
        progress(f"AI判定と話者の推定（Gemini、{len(segments)}文）", None)
    judgement = classifier.classify(
        segments, roles, assign_speakers=True, speaker_note=_speaker_note(manifest), progress=progress
    )
    said = {j.segment_id: j.speaker for j in judgement.items if j.speaker in roles}
    segments = [
        {**s, "speaker": said[s["id"]], "speaker_source": "ai"} if s["id"] in said else s for s in segments
    ]
    loud = relative_loudness([s["level_dbfs"] for s in segments], [s["speaker"] for s in segments])
    segments = [{**s, "loud_db": ld} for s, ld in zip(segments, loud)]
    store.write_json(
        "transcript.json",
        {**transcript, "segments": segments, "segmented_by": "sentences", "speakers_by": classifier.name},
    )
    analysis = to_analysis(judgement, segments, classifier.name)
    store.write_json("analysis.json", analysis)
    return analysis


def classify_session(
    store: SessionStore,
    classifier: Classifier,
    roles: dict[str, str] | None = None,
    progress: Progress | None = None,
) -> dict:
    transcript = store.read_json("transcript.json")
    if not transcript or not transcript.get("segments"):
        raise AnalysisError("transcribe first")
    segments = transcript["segments"]
    manifest_roles = (store.read_json("manifest.json") or {}).get("roles")
    judgement = classifier.classify(segments, roles or manifest_roles or DEFAULT_ROLES, progress=progress)
    analysis = to_analysis(judgement, segments, classifier.name)
    store.write_json("analysis.json", analysis)
    return analysis


FULL_RESOLUTION = 10**9
# The resting stretch is meant to be the first 1-3 minutes. A much longer one means the button was
# pressed late (2026-11-05: at 795 s of 859 s), and would make the whole talk the "usual" level.
REST_MIN_MS = 30_000
REST_MAX_MS = 300_000


def usable_gsr_times(gsr: dict) -> list[int]:
    """Session ms of GSR grid points that hold skin signal (gaps, saturation, off-skin removed)."""
    t, s = gsr_signal(gsr)
    if t.size == 0:
        return []
    return [round(x * 1000) for x in t[~np.isnan(s)]]


def _measured_ratio(times_ms: list[int], end_ms: int) -> float | None:
    return None if end_ms <= 0 else min(1.0, len(times_ms) / (end_ms / 1000 * GSR_HZ))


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
    end_ms = (manifest.get("stop_unix_ms") or start) - start
    reactions, cov, states, measured, extras = {}, {}, {}, {}, {}
    for person in DEVICE_IDS:
        series = device_series(list(store.iter_sensor(person)), start, FULL_RESOLUTION)
        cov[person] = coverage(series)
        reactions[person] = []
        if cov[person]["usable"]:
            phys = person_physiology(person, series, rest_ms)
            reactions[person] = list(phys.reactions)
            states[person] = phys.state
            measured[person] = usable_gsr_times(series["gsr"])
            t_s, s = gsr_signal(series["gsr"])
            grid, hr, _contact = pulse_rate(series["ppg"])
            extras[person] = {
                "ignored": len(phys.ignored_after_gap_ms),
                "trend": gsr_trend(t_s, s) if t_s.size else None,
                "hr": hr_series(grid, hr),
            }
    result = fuse(
        transcript["segments"], store.read_json("analysis.json"), reactions, cov, states, measured, GSR_HZ
    )
    result = {
        **result,
        "gaps": {p: gaps(measured[p], 0, end_ms) for p in measured},
        "hr_series": {p: e["hr"] for p, e in extras.items()},
        "body_summary": {
            p: summarize(
                p, result["rows"], result["unlinked_reactions"], e["ignored"],
                _measured_ratio(measured[p], end_ms), cov[p], result["periods"], e["trend"],
                result["profiles"].get(p),
            )
            for p, e in extras.items()
        },
    }
    store.write_json("candidates.json", result)
    return result
