"""Run the analysis pipeline on scenario sessions and compare with scenario_truth.json.

    python -m tools.eval_scenarios                       # all sessions that have scenario_truth.json
    python -m tools.eval_scenarios --classify --repeat 3 # also ask Gemini, 3 times (consistency)

Truth lines are matched to utterances by time overlap. Reports speaker accuracy,
how starred lines were transcribed, loudness/overlap flags and candidate precision/recall.
"""

from __future__ import annotations

import argparse
import difflib
import json
from pathlib import Path

from server.analysis.classifier import CANDIDATE_LEVEL, GeminiClassifier
from server.analysis.diarization import SherpaDiarizer, models_present
from server.analysis.pipeline import classify_session, transcribe_session
from server.main import DEFAULT_DATA_DIR, ROOT, load_env_file
from server.storage import open_existing
from server.transcription import WhisperTranscriber


def best_match(line: dict, segments: list[dict]) -> dict | None:
    def overlap(s):
        return min(line["end_ms"], s["end_ms"]) - max(line["start_ms"], s["start_ms"])

    cands = [s for s in segments if overlap(s) > 0]
    return max(cands, key=overlap) if cands else None


def similarity(a: str, b: str) -> float:
    strip = str.maketrans("", "", "、。？！?!・ 　")
    return difflib.SequenceMatcher(None, a.translate(strip), b.translate(strip)).ratio()


def evaluate(truth: dict, transcript: dict, analyses: list[dict]) -> dict:
    segs = transcript["segments"]
    offset = transcript["audio_offset_ms"]
    lines = [{**ln, "start_ms": ln["start_ms"] + offset, "end_ms": ln["end_ms"] + offset} for ln in truth["lines"]]
    rows, speaker_hits, speaker_total = [], 0, 0
    for ln in lines:
        seg = best_match(ln, segs)
        if seg and seg.get("speaker"):
            speaker_total += 1
            speaker_hits += seg["speaker"] == ln["speaker"]
        levels = [
            next((i["level"] for i in a["items"] if seg and i["segment_id"] == seg["id"]), None) for a in analyses
        ]
        rows.append({"line": ln, "seg": seg, "levels": levels})
    return {
        "rows": rows,
        "speaker_accuracy": None if not speaker_total else speaker_hits / speaker_total,
        "n_segments": len(segs),
        "n_lines": len(lines),
    }


def print_report(session_id: str, title: str, transcript: dict, result: dict) -> None:
    d = transcript["diarization"]
    print(f"\n=== {session_id} {title}")
    print(f"  utterances {result['n_segments']} / script lines {result['n_lines']}"
          f" | diarization: {d.get('engine') or 'off'} {d.get('error') or ''}"
          f" | speaker acc: {'-' if result['speaker_accuracy'] is None else f'{result['speaker_accuracy']:.0%}'}")
    for r in result["rows"]:
        ln, seg = r["line"], r["seg"]
        star = "★" if ln["starred"] else " "
        if seg is None:
            print(f"  {star}#{ln['no']} {ln['speaker']} [{ln['expected']}] -> (no utterance)")
            continue
        flags = []
        if seg.get("loud_db") is not None and seg["loud_db"] >= transcript["loud_threshold_db"]:
            flags.append(f"loud+{seg['loud_db']}dB")
        if seg.get("overlap"):
            flags.append("overlap")
        lv = "/".join("-" if x is None else str(x) for x in r["levels"]) if r["levels"] else ""
        print(
            f"  {star}#{ln['no']} {ln['speaker']}->{seg.get('speaker') or '?'}"
            f" sim={similarity(ln['text'], seg['text']):.2f} [{ln['expected']}]"
            f"{' level=' + lv if lv else ''} {' '.join(flags)}"
        )
        print(f"      script: {ln['text']}")
        print(f"      asr   : {seg['text']}")


def candidate_scores(results: list[dict], run: int) -> dict:
    tp = fp = fn = 0
    for res in results:
        for r in res["rows"]:
            if not r["line"]["starred"] or not r["levels"]:
                continue
            want = r["line"]["expected"] == "問題候補"
            got = r["levels"][run] is not None and r["levels"][run] >= CANDIDATE_LEVEL
            tp += want and got
            fp += got and not want
            fn += want and not got
    return {"tp": tp, "fp": fp, "fn": fn}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--sessions", nargs="*")
    parser.add_argument("--skip-transcribe", action="store_true", help="reuse existing transcript.json")
    parser.add_argument("--classify", action="store_true", help="send transcripts to Gemini")
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    load_env_file(ROOT / ".env")

    ids = args.sessions or sorted(p.name for p in args.data_dir.iterdir() if (p / "scenario_truth.json").exists())
    transcriber = WhisperTranscriber()
    diarizer = SherpaDiarizer() if models_present() else None
    classifier = GeminiClassifier() if args.classify else None
    results = []
    for sid in ids:
        store = open_existing(args.data_dir, sid)
        truth = store.read_json("scenario_truth.json")
        if args.skip_transcribe and store.read_json("transcript.json"):
            transcript = store.read_json("transcript.json")
        else:
            transcript = transcribe_session(store, transcriber, diarizer)
            # scenario sessions: put the script's speakers in place for the AI step (as a human would)
        analyses = []
        if classifier:
            for _ in range(args.repeat):
                analyses.append(classify_session(store, classifier))
        result = evaluate(truth, transcript, analyses)
        results.append(result)
        print_report(sid, truth["title"], transcript, result)
    if classifier:
        for run in range(args.repeat):
            print(f"\nrun {run + 1}: starred lines, level>={CANDIDATE_LEVEL} vs 問題候補: {json.dumps(candidate_scores(results, run))}")


if __name__ == "__main__":
    main()
