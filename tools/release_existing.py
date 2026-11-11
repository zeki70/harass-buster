"""Release sessions that were analysed before the release rule (server/release.py) existed.

For each session that already has a transcript and no release.json:
- re-run the local fusion with the current code (no Gemini call; a saved analysis.json is reused),
- then mark it released, so its results show on the screens.
Raw files (audio, sensors) are never touched. candidates.json is regenerated from them.

    .venv\\Scripts\\python -m tools.release_existing            # list what would change
    .venv\\Scripts\\python -m tools.release_existing --apply
"""

from __future__ import annotations

import argparse
from pathlib import Path

from server.analysis.pipeline import fuse_session
from server.release import is_released, release
from server.storage import open_existing

DEFAULT_DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "sessions"


def pending(data_dir: Path) -> list[str]:
    out = []
    for d in sorted(data_dir.iterdir()) if data_dir.is_dir() else []:
        if not (d / "manifest.json").exists() or not (d / "transcript.json").exists():
            continue
        if not is_released(open_existing(data_dir, d.name)):
            out.append(d.name)
    return out


def release_one(data_dir: Path, session_id: str) -> dict:
    store = open_existing(data_dir, session_id)
    segments = (store.read_json("transcript.json") or {}).get("segments") or []
    re_fused = bool(segments)
    if re_fused:
        fuse_session(store)
    summary = {"segments": len(segments), "ai": store.read_json("analysis.json") is not None, "legacy": True}
    release(store, summary)
    return {**summary, "re_fused": re_fused}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA_DIR)
    parser.add_argument("--apply", action="store_true", help="actually re-fuse and release")
    args = parser.parse_args()
    todo = pending(args.data_dir)
    if not todo:
        print("nothing to release")
        return
    for sid in todo:
        if not args.apply:
            print(f"would release {sid}")
            continue
        r = release_one(args.data_dir, sid)
        print(f"released {sid}: {r['segments']} segments, AI={'yes' if r['ai'] else 'no'}, re-fused={r['re_fused']}")


if __name__ == "__main__":
    main()
