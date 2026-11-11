"""Build a printable record of chosen scenes for the person to take to a consultation desk.

Rules (PROJECT_SPEC §10, AGENTS.md):
- Only the scenes the person chose, each with its surrounding conversation and timestamps.
- Only the REQUESTER's own physiology. The other participant's health data is never included.
- AI levels are optional and always labelled as a reference, not a finding.
- Nothing is sent from here. The person downloads the file, or sends it to the desk themselves
  (server/consult.py), after seeing a preview.
"""

from __future__ import annotations

import base64
import hashlib
import io
import time
import wave
from dataclasses import dataclass
from datetime import datetime
from html import escape
from pathlib import Path

from ..analysis.classifier import RUBRIC_VERSION
from ..analysis.fusion import CATEGORY_LABELS
from ..storage import SessionStore
from .context import Anchor, ContextSelector, Range

RX_ANCHOR_MS = 10_000
ANSWER_LABELS = {"discomfort": "不快だった", "no_discomfort": "不快ではない", "unsure": "分からない"}
TYPE_LABELS = {
    "mental_attack": "精神的な攻撃",
    "isolation": "人間関係からの切り離し",
    "excessive_demand": "過大な要求",
    "insufficient_demand": "過小な要求",
    "privacy_intrusion": "個の侵害",
    "physical_threat": "身体的な攻撃",
    "interruption_pressure": "遮り・圧力",
}
SIGNAL_LABELS = {"hr": "脈", "eda": "皮膚の電気反応（EDA）"}


class ExportError(ValueError):
    pass


@dataclass(frozen=True)
class ExportRequest:
    by: str
    scenes: tuple[str, ...]
    include_audio: bool
    include_ai: bool


@dataclass(frozen=True)
class Cover:
    """What the person wrote after the meeting. Shown first, in their own words."""

    overall_label: str | None = None
    feedback_note: str | None = None
    message: str | None = None


def _sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def anchors_for(req: ExportRequest, segments: list[dict]) -> list[Anchor]:
    by_id = {s["id"]: s for s in segments}
    out = []
    for key in req.scenes:
        kind, _, rest = key.partition(":")
        if kind == "seg" and rest.isdigit() and int(rest) in by_id:
            s = by_id[int(rest)]
            out.append(Anchor(s["start_ms"], s["end_ms"], key))
        elif kind == "rx":
            person, _, ms = rest.partition(":")
            if person != req.by:
                raise ExportError("他の参加者の生体反応は書き出せません")
            if not ms.isdigit():
                raise ExportError(f"invalid scene key {key!r}")
            out.append(Anchor(int(ms), int(ms) + RX_ANCHOR_MS, key))
        else:
            raise ExportError(f"unknown scene {key!r}")
    if not out:
        raise ExportError("場面を1つ以上選んでください")
    return out


def _clock(ms: int) -> str:
    s = max(0, ms // 1000)
    return f"{s // 60:02d}:{s % 60:02d}"


def _wall(start_unix_ms: int, ms: int) -> str:
    return datetime.fromtimestamp((start_unix_ms + ms) / 1000).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _audio_clip(store: SessionStore, offset_ms: int, rng: Range) -> str | None:
    path = store.dir / "audio.wav"
    if not path.exists():
        return None
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        a = max(0, (rng.start_ms - offset_ms) * sr // 1000)
        b = min(w.getnframes(), (rng.end_ms - offset_ms) * sr // 1000)
        if b <= a:
            return None
        w.setpos(a)
        frames = w.readframes(b - a)
        params = w.getparams()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams(params)
        out.writeframes(frames)
    return "data:audio/wav;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _reaction_text(r: dict) -> str:
    parts = []
    if r.get("gsr_z") is not None:
        parts.append(f"皮膚の電気反応が普段のばらつきの {r['gsr_z']} 倍")
        if r.get("gsr_recovery_s") is not None:
            parts.append(f"半分まで戻るのに {r['gsr_recovery_s']} 秒")
    if r.get("hr_delta_bpm") is not None:
        parts.append(f"その後1分の脈が直前より {r['hr_delta_bpm']:+} bpm")
    if r.get("hr_z") is not None:
        parts.append(f"普段の脈と比べて z={r['hr_z']}")
    if r.get("hr_recovery_s") is not None:
        parts.append(f"脈が戻るまで {r['hr_recovery_s']} 秒")
    if "gsr_settling" in r.get("quality", []):
        parts.append("センサーを付け直した直後（値が落ち着く前）")
    if "ppg_poor" in r.get("quality", []):
        parts.append("脈は測定不良")
    # whether the other person reacted too is their body data: never in this person's record
    return "、".join(parts) or "反応あり"


def _own_physiology(cands: dict | None, by: str, rng: Range) -> tuple[list[dict], list[dict]]:
    if not cands:
        return [], []
    rx = [r for row in cands["rows"] for r in row["reactions"]] + cands["unlinked_reactions"]
    rx = [r for r in rx if r["person"] == by and rng.start_ms <= r["t_ms"] <= rng.end_ms]
    periods = [
        p for p in cands.get("periods", [])
        if p["person"] == by and p["start_ms"] <= rng.end_ms and p["end_ms"] >= rng.start_ms
    ]
    return sorted(rx, key=lambda r: r["t_ms"]), periods


CSS = """
body{font:14px/1.6 "Yu Gothic UI","Hiragino Sans",system-ui,sans-serif;color:#1d2330;background:#fff;max-width:900px;margin:24px auto;padding:0 16px}
h1{font-size:20px}h2{font-size:16px;border-bottom:1px solid #ccd;padding-bottom:4px;margin-top:28px}
.note{background:#f6f7f9;border:1px solid #e4e7ec;padding:8px 12px;border-radius:6px;font-size:13px}
table{border-collapse:collapse;width:100%;font-size:13px}td,th{border-bottom:1px solid #e4e7ec;padding:4px 6px;vertical-align:top;text-align:left}
tr.anchor td{background:#fff4e5}.muted{color:#667085;font-size:12px}code{font-size:11px;word-break:break-all}
audio{width:100%;margin:6px 0}
blockquote{white-space:pre-wrap;border-left:3px solid #ccd;margin:4px 0 12px;padding:4px 12px}
@media print{audio{display:none}.noprint{display:none}}
"""


def _row_html(seg: dict, start_unix_ms: int, anchor: bool, report: dict | None, ai: dict | None, fused: dict | None) -> str:
    cells = [
        f"<td>{_clock(seg['start_ms'])}<div class=muted>{escape(_wall(start_unix_ms, seg['start_ms']))}</div></td>",
        f"<td>{escape(seg.get('speaker') or '?')}</td>",
        f"<td>{escape(seg['text'])}",
    ]
    extra = []
    if report:
        note = f"（{escape(report['note'])}）" if report.get("note") else ""
        extra.append(f"本人の評価: <b>{escape(ANSWER_LABELS.get(report['answer'], report['answer']))}</b>{note}")
    if ai is not None:
        types = "・".join(TYPE_LABELS.get(t, t) for t in ai.get("types", []))
        reason = f" — {escape(ai['reason'])}" if ai.get("reason") else ""
        extra.append(f"AIの目安: 段階{ai['level']}{('（' + escape(types) + '）') if types else ''}{reason}")
        shown = (fused or {}).get("display_level")
        if shown is not None and shown != ai["level"]:
            extra.append(f"振り返りの優先度: {shown}（聞き手の身体の反応により+1。AIの段階は{ai['level']}のまま）")
    if ai is not None and fused and fused.get("category"):
        extra.append(f"区分: {escape(CATEGORY_LABELS[fused['category']])}")
    cells[-1] += "".join(f"<div class=muted>{e}</div>" for e in extra) + "</td>"
    return f"<tr class={'anchor' if anchor else ''}>{''.join(cells)}</tr>"


def _range_html(idx: int, rng: Range, ctx: dict, req: ExportRequest, store: SessionStore) -> str:
    start_unix = ctx["start_unix_ms"]
    anchor_ids = {int(k[4:]) for k in rng.anchors if k.startswith("seg:")}
    ai_items = {i["segment_id"]: i for i in (ctx["analysis"] or {}).get("items", [])} if req.include_ai else {}
    fused = {r["segment_id"]: r for r in (ctx["candidates"] or {}).get("rows", [])}
    rows = [
        _row_html(
            s, start_unix, s["id"] in anchor_ids, ctx["self_report"].get(f"seg:{s['id']}"),
            ai_items.get(s["id"]) if req.include_ai else None, fused.get(s["id"]),
        )
        for s in ctx["segments"]
        if s["end_ms"] >= rng.start_ms and s["start_ms"] <= rng.end_ms
    ]
    rx, periods = _own_physiology(ctx["candidates"], req.by, rng)
    phys = "".join(
        f"<li>{_clock(r['t_ms'])}（{escape(_wall(start_unix, r['t_ms']))}）: {escape(_reaction_text(r))}"
        + (f" — 本人の評価: {escape(ANSWER_LABELS[a['answer']])}" if (a := ctx["self_report"].get(f"rx:{req.by}:{r['t_ms']}")) else "")
        + "</li>"
        for r in rx
    ) + "".join(
        f"<li>{_clock(p['start_ms'])}〜{_clock(p['end_ms'])}: {SIGNAL_LABELS[p['signal']]}が普段より高い状態（最大 z={p['peak_z']}）</li>"
        for p in periods
    )
    clip = _audio_clip(store, ctx["audio_offset_ms"], rng) if req.include_audio else None
    return (
        f"<h2>場面 {idx}: {_clock(rng.start_ms)}〜{_clock(rng.end_ms)}"
        f"（{escape(_wall(start_unix, rng.start_ms))} 〜 {escape(_wall(start_unix, rng.end_ms)[11:])}）</h2>"
        + (f'<audio controls src="{clip}"></audio>' if clip else "")
        + "<table><tr><th>時刻</th><th>話者</th><th>発言</th></tr>" + "".join(rows) + "</table>"
        + (f"<p><b>{escape(req.by)}さん自身の身体の記録</b></p><ul>{phys}</ul>" if phys else "")
    )


PROFILE_REFERENCE = {"rest": "面談冒頭の安静区間", "session": "この会話全体"}


def _profile_html(by: str, profile: dict | None) -> str:
    if not profile or profile.get("hr_median_bpm") is None:
        return ""
    spread = f"（ばらつき ±{profile['hr_spread_bpm']}）" if profile.get("hr_spread_bpm") is not None else ""
    ref = PROFILE_REFERENCE.get(profile.get("reference"), "この会話全体")
    return f"<p class=muted>{escape(by)}さんの普段の値（{ref}の中央値）: 脈 {profile['hr_median_bpm']} bpm{spread}</p>"


def _cover_html(cover: Cover | None) -> str:
    if cover is None:
        return ""
    items = []
    if cover.overall_label:
        items.append(f"<p>面談後のふりかえり: <b>{escape(cover.overall_label)}</b></p>")
    if cover.feedback_note:
        items.append(f"<p>ふりかえりのメモ:</p><blockquote>{escape(cover.feedback_note)}</blockquote>")
    if cover.message:
        items.append(f"<p>相談窓口へのメッセージ:</p><blockquote>{escape(cover.message)}</blockquote>")
    return "<h2>本人が書いたこと</h2>" + "".join(items) if items else ""


def _scene_ranges(store: SessionStore, req: ExportRequest, selector: ContextSelector, manifest: dict) -> tuple[list, list]:
    """No scenes is allowed only for a desk report (the person's own words, no conversation)."""
    transcript = store.read_json("transcript.json")
    if not req.scenes:
        return [], (transcript or {}).get("segments") or []
    if not transcript or not transcript.get("segments"):
        raise ExportError("文字起こしがありません")
    segments = transcript["segments"]
    duration_ms = (manifest.get("stop_unix_ms") or manifest["start_unix_ms"]) - manifest["start_unix_ms"]
    end = max(duration_ms, max(s["end_ms"] for s in segments))
    return selector.select(anchors_for(req, segments), segments, end), segments


def build_report(
    store: SessionStore, req: ExportRequest, selector: ContextSelector, cover: Cover | None = None
) -> tuple[str, dict]:
    if req.by not in ("A", "B"):
        raise ExportError("by must be A or B")
    if not req.scenes and cover is None:
        raise ExportError("場面を1つ以上選んでください")
    manifest = store.read_json("manifest.json") or {}
    if "start_unix_ms" not in manifest:
        raise ExportError("セッションの記録が不完全です")
    ranges, segments = _scene_ranges(store, req, selector, manifest)
    transcript = store.read_json("transcript.json") or {}
    ctx = {
        "start_unix_ms": manifest["start_unix_ms"],
        "segments": segments,
        "audio_offset_ms": transcript.get("audio_offset_ms", 0),
        "analysis": store.read_json("analysis.json"),
        "candidates": store.read_json("candidates.json"),
        "self_report": store.read_json("self_report.json") or {},
    }
    hashes = {
        name: _sha256(store.dir / name)
        for name in ("manifest.json", "audio.wav", "transcript.json", f"sensor_{req.by}.jsonl")
    }
    created = int(time.time() * 1000)
    profile = ((ctx["candidates"] or {}).get("profiles") or {}).get(req.by)
    body = (
        f"<h1>会話の記録（{escape(req.by)}さんによる書き出し）</h1>"
        f"<p>セッション <code>{escape(store.session_id)}</code> ／ 記録開始 {escape(_wall(manifest['start_unix_ms'], 0))}"
        f" ／ 書き出し {escape(datetime.fromtimestamp(created / 1000).astimezone().strftime('%Y-%m-%d %H:%M'))}</p>"
        "<div class=note>この資料は、本人が振り返りと相談のために選んだ場面と、その前後の会話です。"
        + ("AIの「段階」は厚生労働省のパワハラの類型に照らした目安で、ハラスメントの認定ではありません。" if req.include_ai else "")
        + "身体の記録は緊張などの手がかりで、不快感の証明ではありません。相手の身体のデータは含めていません。"
        "話者・文字起こしは自動処理のため、誤りを含むことがあります（録音が正です）。</div>"
        + _cover_html(cover)
        + (_profile_html(req.by, profile) if ranges else "")
        + "".join(_range_html(i + 1, r, ctx, req, store) for i, r in enumerate(ranges))
        + "<h2>元データとの照合用</h2><p class=muted>元の記録ファイルの SHA-256。改変されていないことの確認に使えます。</p><ul>"
        + "".join(f"<li>{escape(n)}: <code>{h or '（なし）'}</code></li>" for n, h in hashes.items())
        + f"</ul><p class=muted>切り出し方法: {escape(selector.name)} ／ 判定基準: rubric {RUBRIC_VERSION}</p>"
    )
    html = f'<!doctype html><html lang="ja"><head><meta charset="utf-8"><title>会話の記録 {escape(store.session_id)}</title><style>{CSS}</style></head><body>{body}</body></html>'
    summary = {
        "created_unix_ms": created,
        "by": req.by,
        "ranges": [{"start_ms": r.start_ms, "end_ms": r.end_ms, "anchors": list(r.anchors)} for r in ranges],
        "include_audio": req.include_audio,
        "include_ai": req.include_ai,
        "selector": selector.name,
        "hashes": hashes,
    }
    return html, summary
