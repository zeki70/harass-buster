"""Turn docs/scenarios/*.md into synthetic sessions (Windows TTS) for pipeline checks.

    python -m tools.tts_scenario                         # all scenarios -> data/sessions/tts-S1 ...
    python -m tools.tts_scenario --only S2 --suffix b
    python -m tools.tts_scenario --with-physiology   # + fabricated GSR/PPG -> tts-S1-phys ...

Each session gets audio.wav, manifest.json and scenario_truth.json (line timings + intended labels).
Synthetic voices are NOT a substitute for real recordings: they test plumbing, not accuracy.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import tempfile
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

import numpy as np

from server.main import DEFAULT_DATA_DIR, ROOT
from server.storage import SessionStore

from .synth_physiology import PlannedReaction, synth_rows

SCENARIO_FILE = ROOT / "docs" / "scenarios" / "recording_test_v1.md"
PS_SCRIPT = Path(__file__).with_name("tts_winrt.ps1")
SR = 16_000
VOICES = {"A": "Microsoft Ichiro", "B": "Microsoft Ayumi"}
GAP_S = 0.7
OVERLAP_S = 0.8  # how early a "被せて" line starts before the previous line ends
LEAD_SILENCE_S = 2.0
# Test-only: lines spoken louder/faster to exercise the loudness feature. (scenario, line#)
LOUD_LINES = {("S2", 3), ("S2", 5), ("S3", 3)}
# --with-physiology: resting baseline before the talk (PROJECT_SPEC §7.2) and a tail for recovery
PHYS_LEAD_S = 60.0
PHYS_TAIL_S = 75.0
# Fabricated reactions for the demo, chosen to exercise every fusion category:
#   (scenario, line#) -> {person: (gsr_strength, hr_delta_bpm, sustain_s)}
# S1#3 strict-but-fair feedback WITH a reaction -> "ask" (counterexample A)
# S2#7 problem line WITHOUT a reaction -> "audio_only" (counterexample C)
SYNTH_REACTIONS = {
    ("S1", 3): {"B": (0.9, 6, 30)},
    ("S2", 3): {"B": (1.4, 10, 90)},
    ("S2", 5): {"B": (1.6, 12, 150)},
    ("S3", 3): {"B": (1.2, 8, 60)},
    ("S3", 5): {"B": (1.1, 9, 120)},
    ("S4", 3): {"B": (1.4, 9, 120)},
}
# Shared external event (e.g. a door slam) a few seconds into the talk: both react -> counterexample D
SYNTH_EXTERNAL = {"S5": 4.0}

SECTION_RE = re.compile(r"^## (S\d+): (.+?)(?:\s+—.*)?$")
ROW_RE = re.compile(r"^\|\s*(\d+)\s*\|\s*([AB])\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|$")
STAGE_RE = re.compile(r"（[^）]*）")


@dataclass(frozen=True)
class Line:
    scenario: str
    no: int
    speaker: str
    raw: str
    expected: str

    @property
    def starred(self) -> bool:
        return "★" in self.raw

    @property
    def overlaps_previous(self) -> bool:
        return "被せ" in self.raw

    @property
    def spoken(self) -> str:
        return STAGE_RE.sub("", self.raw).replace("★", "").replace("——", "").strip()


def parse_scenarios(path: Path) -> dict[str, tuple[str, list[Line]]]:
    scenarios: dict[str, tuple[str, list[Line]]] = {}
    current = None
    for text in path.read_text(encoding="utf-8").splitlines():
        if m := SECTION_RE.match(text.strip()):
            current = m.group(1)
            scenarios[current] = (m.group(2), [])
        elif current and (m := ROW_RE.match(text.strip())):
            scenarios[current][1].append(Line(current, int(m[1]), m[2], m[3], m[4]))
    return scenarios


def _ssml(line: Line) -> str:
    body = escape(line.spoken)
    if (line.scenario, line.no) in LOUD_LINES:
        body = f'<prosody volume="x-loud" rate="fast" pitch="+8%">{body}</prosody>'
    else:
        body = f'<prosody volume="medium">{body}</prosody>'
    return f'<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="ja-JP">{body}</speak>'


def synthesize(lines: list[Line], workdir: Path) -> list[np.ndarray]:
    jobs = [
        {"voice": VOICES[ln.speaker], "ssml": _ssml(ln), "out": str(workdir / f"{i:04d}.wav")}
        for i, ln in enumerate(lines)
    ]
    jobs_path = workdir / "jobs.json"
    jobs_path.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(PS_SCRIPT), "-Jobs", str(jobs_path)],
        check=True,
    )
    return [read_wav_mono_16k(Path(j["out"])) for j in jobs]


def read_wav_mono_16k(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        data = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError(f"{path.name}: expected 16-bit PCM, got {width * 8}-bit")
    x = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
    x = x.reshape(-1, ch).mean(axis=1)
    if sr != SR:
        t_new = np.arange(int(len(x) * SR / sr)) / SR
        x = np.interp(t_new, np.arange(len(x)) / sr, x).astype(np.float32)
    return x


def mix(
    lines: list[Line], clips: list[np.ndarray], lead_s: float = LEAD_SILENCE_S, tail_s: float = 1.0
) -> tuple[np.ndarray, list[dict]]:
    cursor = lead_s
    placed = []
    for ln, clip in zip(lines, clips):
        start = cursor - OVERLAP_S if ln.overlaps_previous and placed else cursor
        start = max(start, lead_s)
        end = start + len(clip) / SR
        placed.append((ln, clip, start, end))
        cursor = max(cursor, end) + GAP_S
    total = np.zeros(int((cursor + tail_s) * SR), dtype=np.float32)
    truth = []
    for ln, clip, start, end in placed:
        i = int(start * SR)
        total[i : i + len(clip)] += clip * 0.7
        truth.append(
            {
                "no": ln.no,
                "speaker": ln.speaker,
                "text": ln.spoken,
                "expected": ln.expected,
                "starred": ln.starred,
                "start_ms": round(start * 1000),
                "end_ms": round(end * 1000),
                "loud_tts": (ln.scenario, ln.no) in LOUD_LINES,
                "synth_reaction": SYNTH_REACTIONS.get((ln.scenario, ln.no)),
            }
        )
    return np.clip(total, -1, 1), truth


def planned_reactions(scenario: str, truth: list[dict], lead_s: float) -> dict[str, list[PlannedReaction]]:
    plan: dict[str, list[PlannedReaction]] = {"A": [], "B": []}
    for ln in truth:
        for person, (g, hr, sus) in (SYNTH_REACTIONS.get((scenario, ln["no"])) or {}).items():
            plan[person].append(PlannedReaction(ln["end_ms"] / 1000 - 0.5, g, hr, sus))
    if scenario in SYNTH_EXTERNAL:
        t = lead_s + SYNTH_EXTERNAL[scenario]
        for person in plan:
            plan[person].append(PlannedReaction(t, 1.0, 4, 15))
    return plan


def write_session(
    data_dir: Path,
    session_id: str,
    title: str,
    audio: np.ndarray,
    truth: list[dict],
    physiology: dict[str, list[PlannedReaction]] | None = None,
) -> Path:
    store = SessionStore(data_dir, session_id)
    store.create()
    pcm = (audio * 32767).astype(np.int16).tobytes()
    with wave.open(str(store.dir / "audio.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm)
    start = int(time.time() * 1000)
    duration_ms = round(len(audio) / SR * 1000)
    store.write_json(
        "manifest.json",
        {
            "session_id": session_id,
            "protocol_version": 1,
            "start_unix_ms": start,
            "stop_unix_ms": start + duration_ms,
            "record_audio": True,
            "consent_confirmed": True,
            "note": f"synthetic TTS: {title}",
            "audio": {
                "path": "audio.wav",
                "sample_rate": SR,
                "start_unix_ms": start,
                "stop_unix_ms": start + duration_ms,
                "frames": len(audio),
                "duration_s": round(len(audio) / SR, 3),
                "input_device": "windows-tts",
                "error": None,
            },
        },
    )
    truth_doc = {"title": title, "voices": VOICES, "lines": truth}
    if physiology is not None:
        for i, (person, plan) in enumerate(physiology.items()):
            store.append_sensor(person, synth_rows(person, len(audio) / SR, plan, start, seed=i + 7))
        store.close()
        truth_doc["physiology"] = "fabricated by tools/synth_physiology.py (demo only)"
        truth_doc["planned_reactions"] = {p: [r.__dict__ for r in rs] for p, rs in physiology.items()}
    if physiology is not None:
        manifest = store.read_json("manifest.json") or {}
        store.write_json("manifest.json", {**manifest, "baseline": {"start_ms": 0, "end_ms": round(PHYS_LEAD_S * 1000)}})
    store.write_json("scenario_truth.json", truth_doc)
    return store.dir


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenarios", type=Path, default=SCENARIO_FILE)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--only", nargs="*", help="e.g. S1 S3")
    parser.add_argument("--suffix", default="", help="appended to session ids to avoid collisions")
    parser.add_argument("--with-physiology", action="store_true", help="add a 60 s baseline and fabricated GSR/PPG")
    args = parser.parse_args()

    scenarios = parse_scenarios(args.scenarios)
    for sid, (title, lines) in scenarios.items():
        if args.only and sid not in args.only:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            clips = synthesize(lines, Path(tmp))
        phys = args.with_physiology
        audio, truth = mix(lines, clips, PHYS_LEAD_S, PHYS_TAIL_S) if phys else mix(lines, clips)
        suffix = args.suffix or ("phys" if phys else "")
        session_id = f"tts-{sid}{('-' + suffix) if suffix else ''}"
        plan = planned_reactions(sid, truth, PHYS_LEAD_S) if phys else None
        out = write_session(args.data_dir, session_id, f"{sid}: {title}", audio, truth, plan)
        print(f"{session_id}: {len(lines)} lines, {len(audio) / SR:.1f}s -> {out}")


if __name__ == "__main__":
    main()
