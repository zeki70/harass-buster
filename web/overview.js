"use strict";
// Operator screen, demo mode only: both people's results after the one-button analysis
// (GET /api/sessions/<id>/overview). Self-reports, feedback and sent reports are not included.

const OV_TYPES = {
  mental_attack: "精神的な攻撃",
  isolation: "切り離し",
  excessive_demand: "過大な要求",
  insufficient_demand: "過小な要求",
  privacy_intrusion: "個の侵害",
  physical_threat: "身体的な攻撃",
  interruption_pressure: "遮り・圧力",
};
const OV_CATEGORY = {
  priority: ["振り返り優先", "lv3", "発言の段階が高く、聞き手に反応あり"],
  audio_only: ["発言由来", "lv2", "発言の段階が高い。聞き手の反応は検出されず（反応がない＝問題ない、ではない）"],
  ask: ["本人に確認", "lv1", "聞き手に反応あり。発言の段階は低い。原因は決めつけない"],
  ask_external: ["同時反応", "", "A・B両方が同時に反応。外部要因の可能性"],
};
let ov = null; // { id, data, tMax }

function ovReactionText(r) {
  const parts = [r.gsr_z != null ? `${r.person}: GSR反応 z=${r.gsr_z}` : `${r.person}: 脈が普段より高い（GSRの反応なし）`];
  if (r.hr_delta_bpm != null) parts.push(`脈 ${r.hr_delta_bpm >= 0 ? "+" : ""}${r.hr_delta_bpm}bpm/1分`);
  if (r.quality?.includes("ppg_poor")) parts.push("脈は測定不良");
  if (r.quality?.includes("gsr_settling")) parts.push("付け直した直後");
  if (r.simultaneous) parts.push("A・B同時");
  return parts.join(" / ");
}

function ovAudioOffset() {
  return ov?.data.transcript?.audio_offset_ms
    ?? ((ov?.data.manifest.audio?.start_unix_ms ?? 0) - (ov?.data.manifest.start_unix_ms ?? 0));
}

function ovSeek(sessionMs) {
  const a = $("ov-audio");
  if (!a.src) return;
  a.currentTime = Math.max(0, (sessionMs - ovAudioOffset()) / 1000);
  a.play();
}

function drawOverview() {
  if (!ov) return;
  const segs = ov.data.transcript?.segments || [];
  const marks = segs.map((s) => s.start_ms);
  const cursor = $("ov-audio").src ? $("ov-audio").currentTime * 1000 + ovAudioOffset() : null;
  const c = ov.data.candidates;
  const reactions = c ? [...c.rows.flatMap((r) => r.reactions || []), ...c.unlinked_reactions] : [];
  for (const d of DEVICES) {
    const dev = ov.data.devices[d];
    const color = cssVar(d === "A" ? "--trace-a" : "--trace-b");
    const linked = new Set((c?.rows || []).flatMap((r) => r.reactions || []));
    const events = reactions.filter((r) => r.person === d).map((r) => ({ t: r.t_ms, linked: linked.has(r) }));
    const bands = (signal) => (c?.periods || []).filter((p) => p.person === d && p.signal === signal)
      .map((p) => [p.start_ms, p.end_ms]);
    const gaps = c?.gaps?.[d] || [];
    drawSeries($(`ov-${d}-gsr`), dev.gsr.t, dev.gsr.adc, 0, ov.tMax, color, { marks, cursor, events, gaps, bands: bands("eda") });
    const pulse = pulseSeries(c, d, dev);
    $(`ov-${d}-ppg`).dataset.label = `${d} ${pulse.label}`;
    drawSeries($(`ov-${d}-ppg`), pulse.t, pulse.v, 0, ov.tMax, color,
      { marks, cursor, events, gaps, bands: bands("hr"), unit: pulse.unit, minValid: pulse.minValid });
  }
  const now = segs.findIndex((s) => cursor >= s.start_ms && cursor < s.end_ms);
  document.querySelectorAll("#ov-transcript li").forEach((li, i) => li.classList.toggle("current", i === now));
}

function ovSegmentItem(seg, row, j, transcript) {
  const li = document.createElement("li");
  const time = document.createElement("time");
  time.textContent = fmtClock(seg.start_ms);
  const who = document.createElement("span");
  who.textContent = seg.speaker || "話者?";
  const text = document.createElement("span");
  text.className = "text";
  text.textContent = seg.text;
  const badges = document.createElement("span");
  badges.className = "badges";
  const effect = bodyEffectBadge(row);
  if (effect) badges.append(effect);
  if (row?.category) {
    const [label, cls, title] = OV_CATEGORY[row.category];
    badges.append(badge(label, `cat ${cls}`, title));
  }
  if (seg.loud_db != null && seg.loud_db >= transcript.loud_threshold_db) badges.append(badge(`大声 +${seg.loud_db}dB`, "loud"));
  if (j) {
    badges.append(badge(`L${j.level}`, `lv${j.level}`, "rubric v1 の段階（0〜3）"));
    for (const t of j.types) badges.append(badge(OV_TYPES[t] || t));
  }
  li.append(time, who, text, badges);
  const details = [];
  if (j && j.level > 0 && j.reason) details.push(`AI: ${j.reason}`);
  for (const r of row?.reactions || []) details.push(`生体: ${ovReactionText(r)}`);
  for (const d of details) {
    const span = document.createElement("span");
    span.className = "reason";
    span.textContent = d;
    li.append(span);
  }
  li.classList.toggle("candidate", ["priority", "audio_only"].includes(row?.category));
  const e = bodyEffect(row);
  li.classList.toggle("body-changed", !!e && ["raised", "only"].includes(e.kind));
  li.classList.toggle("body-unmeasured", e?.kind === "unmeasured");
  li.addEventListener("click", () => ovSeek(seg.start_ms));
  return li;
}

function renderOverviewLists() {
  const transcript = ov.data.transcript || { segments: [] };
  const judged = new Map((ov.data.analysis?.items || []).map((i) => [i.segment_id, i]));
  const fused = new Map((ov.data.candidates?.rows || []).map((r) => [r.segment_id, r]));
  $("ov-transcript").replaceChildren(
    ...transcript.segments.map((s) => ovSegmentItem(s, fused.get(s.id), judged.get(s.id), transcript)),
  );
  const unlinked = ov.data.candidates?.unlinked_reactions || [];
  $("ov-unlinked-wrap").hidden = !unlinked.length;
  $("ov-unlinked").replaceChildren(...unlinked.map((r) => {
    const li = document.createElement("li");
    const time = document.createElement("time");
    time.textContent = fmtClock(r.t_ms);
    const text = document.createElement("span");
    text.className = "text";
    text.textContent = ovReactionText(r);
    li.append(time, text);
    li.addEventListener("click", () => ovSeek(r.t_ms - 3000));
    return li;
  }));
}

async function renderOverview() {
  const box = $("overview");
  if (!demoMode || !current?.data.released) { box.hidden = true; ov = null; return; }
  const id = current.id;
  try {
    const data = await api("GET", `/api/sessions/${encodeURIComponent(id)}/overview`);
    if (current?.id !== id) return;
    const m = data.manifest;
    ov = { id, data, tMax: Math.max(1000, (m.stop_unix_ms || Date.now()) - m.start_unix_ms) };
    box.hidden = false;
    $("ov-audio").hidden = !m.audio;
    if (m.audio) $("ov-audio").src = `/api/sessions/${encodeURIComponent(id)}/audio`;
    renderOverviewLists();
    for (const d of DEVICES) {
      renderBodySummary($(`ov-summary-${d}`), data.candidates?.body_summary?.[d], `${d}さんの身体のデータが結果に与えた影響`);
    }
    drawOverview();
  } catch (err) {
    box.hidden = true;
    ov = null;
    $("job").textContent = `2人の結果を読み込めません: ${err.message}`;
  }
}

$("ov-audio").addEventListener("timeupdate", drawOverview);
document.querySelectorAll("#ov-charts canvas").forEach((cv) =>
  cv.addEventListener("click", (e) => ov && ovSeek((e.offsetX / cv.clientWidth) * ov.tMax)));
window.addEventListener("resize", drawOverview);
