"use strict";

const LIVE_WINDOW_MS = 30_000;
const LIVE_FPS = 10;
const JOB_POLL_MS = 2000;
const DEVICES = ["A", "B"];
const $ = (id) => document.getElementById(id);

// ---------- chart --------------------------------------------------------
function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function drawSeries(canvas, ts, vs, tMin, tMax, color, opts = {}) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== w * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = cssVar("--muted");
  ctx.font = "11px system-ui";
  ctx.fillText(canvas.dataset.label, 6, 13);
  for (const [a, b] of opts.bands || []) {
    const x0 = ((a - tMin) / (tMax - tMin)) * w, x1 = ((b - tMin) / (tMax - tMin)) * w;
    ctx.fillStyle = cssVar("--band");
    ctx.fillRect(x0, 0, Math.max(2, x1 - x0), h);
  }
  for (const m of opts.marks || []) {
    const x = ((m - tMin) / (tMax - tMin)) * w;
    ctx.fillStyle = cssVar("--line");
    ctx.fillRect(x, 0, 1, h);
  }
  if (ts.length < 2) {
    ctx.fillText("データなし", w / 2 - 24, h / 2);
  } else {
    let lo = Infinity, hi = -Infinity;
    for (let i = 0; i < vs.length; i++) {
      if (ts[i] >= tMin) { lo = Math.min(lo, vs[i]); hi = Math.max(hi, vs[i]); }
    }
    if (hi - lo < 1) { hi += 1; lo -= 1; }
    const pad = 16;
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    let started = false;
    for (let i = 0; i < ts.length; i++) {
      if (ts[i] < tMin) continue;
      const x = ((ts[i] - tMin) / (tMax - tMin)) * w;
      const y = pad + (1 - (vs[i] - lo) / (hi - lo)) * (h - pad - 4);
      started ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      started = true;
    }
    ctx.stroke();
    ctx.fillStyle = cssVar("--muted");
    ctx.fillText(`${Math.round(lo)}–${Math.round(hi)}`, w - 90, 13);
  }
  for (const ev of opts.events || []) {
    const x = ((ev - tMin) / (tMax - tMin)) * w;
    ctx.fillStyle = cssVar("--bad");
    ctx.beginPath();
    ctx.moveTo(x, h - 2); ctx.lineTo(x - 5, h - 10); ctx.lineTo(x + 5, h - 10);
    ctx.fill();
  }
  if (opts.cursor != null) {
    const x = ((opts.cursor - tMin) / (tMax - tMin)) * w;
    ctx.fillStyle = cssVar("--cursor");
    ctx.fillRect(x, 0, 2, h);
  }
}

// ---------- device cards --------------------------------------------------
function fmtFlag(value, goodWhenTrue, yes, no) {
  if (value == null) return `<span class="warn">未取得</span>`;
  const good = value === goodWhenTrue;
  return `<span class="${good ? "ok" : "bad"}">${value ? yes : no}</span>`;
}

function renderDevice(d) {
  const el = $(`dev-${d.device_id}`);
  const rate = (k) => (d.rates_hz[k] == null ? "–" : `${d.rates_hz[k]} Hz`);
  const loss = d.loss_ratio == null ? "–" : `${(d.loss_ratio * 100).toFixed(1)}% (${d.missing})`;
  el.innerHTML = `
    <h3>端末 ${d.device_id}
      <span class="pill ${d.connected_recently ? "on" : "off"}">${d.connected_recently ? "受信中" : "未受信"}</span></h3>
    <dl>
      <dt>GSR / PPG</dt><dd>${rate("gsr")} / ${rate("ppg")}</dd>
      <dt>欠損</dt><dd>${loss}</dd>
      <dt>再起動</dt><dd>${d.seq_resets}</dd>
      <dt>PPG指接触</dt><dd>${fmtFlag(d.ppg_contact, true, "あり", "なし?")}</dd>
      <dt>GSR飽和</dt><dd>${fmtFlag(d.gsr_saturated, false, "飽和?", "正常範囲")}</dd>
      <dt>最終status</dt><dd>${d.last_status ? escapeHtml(d.last_status) : "–"}</dd>
    </dl>`;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ---------- live ----------------------------------------------------------
const live = Object.fromEntries(
  DEVICES.flatMap((d) => ["gsr", "ppg"].map((k) => [`${d}-${k}`, { t: [], v: [] }]))
);
let liveHidden = false;
let serverNow = Date.now();

function pushLive(msg) {
  for (const kind of ["gsr", "ppg"]) {
    const buf = live[`${msg.device_id}-${kind}`];
    for (const [t, v] of msg[kind]) { buf.t.push(t); buf.v.push(v); }
    const cutoff = buf.t[buf.t.length - 1] - LIVE_WINDOW_MS;
    let drop = 0;
    while (drop < buf.t.length && buf.t[drop] < cutoff) drop++;
    if (drop) { buf.t.splice(0, drop); buf.v.splice(0, drop); }
  }
}

function renderLive() {
  if (!liveHidden) {
    const tMax = serverNow, tMin = tMax - LIVE_WINDOW_MS;
    for (const d of DEVICES) {
      for (const k of ["gsr", "ppg"]) {
        const b = live[`${d}-${k}`];
        drawSeries($(`live-${d}-${k}`), b.t, b.v, tMin, tMax, cssVar(d === "A" ? "--trace-a" : "--trace-b"));
      }
    }
  }
  serverNow += 1000 / LIVE_FPS;
}

// ---------- session control ----------------------------------------------
function renderSession(s) {
  $("session-idle").hidden = !!s;
  $("session-active").hidden = !s;
  if (s) {
    $("active-id").textContent = s.session_id;
    $("elapsed").textContent = fmtClock(s.elapsed_ms);
    $("rec-badge").hidden = !s.recording_audio;
  }
}

function fmtClock(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail ? JSON.stringify(data.detail) : `HTTP ${res.status}`);
  return data;
}

$("consent").addEventListener("change", (e) => { $("start").disabled = !e.target.checked; });

$("start").addEventListener("click", async () => {
  $("session-msg").textContent = "";
  try {
    await api("POST", "/api/sessions", {
      session_id: $("sid").value.trim() || null,
      record_audio: $("rec-audio").checked,
      consent_confirmed: $("consent").checked,
      body_led_people: DEVICES.filter((d) => $(`body-${d}`).checked),
    });
    $("consent").checked = false;
    $("start").disabled = true;
  } catch (err) {
    $("session-msg").textContent = `開始できません: ${err.message}`;
  }
});

$("baseline-end").addEventListener("click", async () => {
  try {
    const b = await api("POST", "/api/sessions/baseline-end");
    $("session-msg").textContent = "";
    $("baseline-end").textContent = `安静区間を記録しました（${fmtClock(b.end_ms)}まで）`;
    $("baseline-end").disabled = true;
  } catch (err) {
    $("session-msg").textContent = `記録できません: ${err.message}`;
  }
});

$("stop").addEventListener("click", async () => {
  $("baseline-end").disabled = false;
  $("baseline-end").textContent = "安静の記録を終える（ここから会話）";
  try {
    const manifest = await api("POST", "/api/sessions/stop");
    await loadSessionList(manifest.session_id);
    await openReview(manifest.session_id);
  } catch (err) {
    $("session-msg").textContent = `停止できません: ${err.message}`;
  }
});

$("toggle-live").addEventListener("click", () => {
  liveHidden = !liveHidden;
  $("live").hidden = liveHidden;
  $("toggle-live").textContent = liveHidden ? "表示" : "隠す";
});

// ---------- live LED ------------------------------------------------------
let ledSessionRunning = false;

function renderLed(live) {
  const sessionEnded = ledSessionRunning && !live;
  ledSessionRunning = !!live;
  for (const d of DEVICES) {
    if (sessionEnded) $(`body-${d}`).checked = false; // consent is per session, never carried over
    const count = live ? live.led[d] : 0;
    const row = $(`led-${d}`);
    [...row.children].forEach((dot, i) => dot.classList.toggle("on", i < count));
    row.setAttribute("aria-label", `${d}の手元のLED ${count}個点灯`);
    $(`press-${d}`).disabled = !live;
    if (live) $(`body-${d}`).checked = live.body_opt_in[d];
  }
}

async function pressButton(person) {
  try {
    await api("POST", `/api/live/button/${person}`);
    $("live-msg").textContent = "";
  } catch (err) {
    $("live-msg").textContent = `ボタンを送れません: ${err.message}`;
  }
}

for (const d of DEVICES) {
  $(`press-${d}`).addEventListener("click", () => pressButton(d));
  $(`body-${d}`).addEventListener("change", async (e) => {
    if ($("session-active").hidden) return; // sent with the start request instead
    try {
      await api("PUT", `/api/live/body-opt-in/${d}`, { enabled: e.target.checked });
      $("live-msg").textContent = "";
    } catch (err) {
      $("live-msg").textContent = `切り替えられません: ${err.message}`;
    }
  });
}

document.addEventListener("keydown", (e) => {
  if (e.repeat || e.ctrlKey || e.metaKey || e.altKey) return;
  if (["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName)) return;
  const person = e.key.toUpperCase();
  if (DEVICES.includes(person) && !$("session-active").hidden) pressButton(person);
});

// ---------- review --------------------------------------------------------
let review = null;
const exportSelection = new Set(); // { id, data, tMax }

async function loadSessionList(select) {
  const list = await api("GET", "/api/sessions");
  const sel = $("session-list");
  sel.replaceChildren(new Option("セッションを選択", ""));
  for (const m of list) {
    sel.add(new Option(`${m.session_id}${m.stop_unix_ms ? "" : "（記録中/異常終了）"}`, m.session_id));
  }
  if (select) sel.value = select;
}

async function openReview(id) {
  if (!id) { $("review").hidden = true; review = null; return; }
  const data = await api("GET", `/api/sessions/${encodeURIComponent(id)}/timeline`);
  const m = data.manifest;
  const tMax = Math.max(1000, (m.stop_unix_ms || Date.now()) - m.start_unix_ms);
  review = { id, data, tMax };
  exportSelection.clear();
  $("export-count").textContent = 0;
  $("review").hidden = false;
  const audio = m.audio;
  $("review-meta").textContent =
    `長さ ${fmtClock(tMax)} / 音声: ${audio ? `${audio.duration_s}s (${audio.input_device || "?"})` : "なし"}` +
    (audio && audio.error ? ` / 録音エラー: ${audio.error}` : "") +
    Object.entries(data.candidates?.profiles || {})
      .filter(([, pr]) => pr.hr_median_bpm != null)
      .map(([who, pr]) => ` / ${who}の普段の脈 ${pr.hr_median_bpm}bpm（±${pr.hr_spread_bpm}）`).join("");
  $("audio").hidden = !audio;
  if (audio) $("audio").src = `/api/sessions/${encodeURIComponent(id)}/audio`;
  $("transcribe").disabled = !audio;
  renderTranscript();
  renderJobs(data.jobs);
  drawReview();
}

function audioOffset() {
  return review?.data.transcript?.audio_offset_ms
    ?? ((review?.data.manifest.audio?.start_unix_ms ?? 0) - (review?.data.manifest.start_unix_ms ?? 0));
}

function drawReview() {
  if (!review) return;
  const segs = review.data.transcript?.segments || [];
  const marks = segs.map((s) => s.start_ms);
  const cursor = $("audio").src ? $("audio").currentTime * 1000 + audioOffset() : null;
  for (const d of DEVICES) {
    const dev = review.data.devices[d];
    const color = cssVar(d === "A" ? "--trace-a" : "--trace-b");
    const c = review.data.candidates;
    const events = $("hide-ai").checked || !c ? [] : [
      ...c.rows.flatMap((r) => r.reactions), ...c.unlinked_reactions,
    ].filter((r) => r.person === d).map((r) => r.t_ms);
    const bands = (signal) => ($("hide-ai").checked || !c ? [] : (c.periods || [])
      .filter((p) => p.person === d && p.signal === signal).map((p) => [p.start_ms, p.end_ms]));
    drawSeries($(`rev-${d}-gsr`), dev.gsr.t, dev.gsr.adc, 0, review.tMax, color, { marks, cursor, events, bands: bands("eda") });
    drawSeries($(`rev-${d}-ppg`), dev.ppg.t, dev.ppg.ir, 0, review.tMax, color, { marks, cursor, events, bands: bands("hr") });
  }
  const current = segs.findIndex((s) => cursor >= s.start_ms && cursor < s.end_ms);
  document.querySelectorAll("#transcript li").forEach((li, i) => li.classList.toggle("current", i === current));
}

function seek(sessionMs) {
  const a = $("audio");
  if (!a.src) return;
  a.currentTime = Math.max(0, (sessionMs - audioOffset()) / 1000);
  a.play();
}

const TYPE_LABELS = {
  mental_attack: "精神的な攻撃",
  isolation: "切り離し",
  excessive_demand: "過大な要求",
  insufficient_demand: "過小な要求",
  privacy_intrusion: "個の侵害",
  physical_threat: "身体的な攻撃",
  interruption_pressure: "遮り・圧力",
};

function badge(text, cls, title) {
  const b = document.createElement("span");
  b.className = `badge ${cls || ""}`;
  b.textContent = text;
  if (title) b.title = title;
  return b;
}

const CATEGORY = {
  priority: ["振り返り優先", "lv3", "発言の段階が高く、聞き手に反応あり"],
  audio_only: ["発言由来", "lv2", "発言の段階が高い。聞き手の反応は検出されず（反応がない＝問題ない、ではない）"],
  ask: ["本人に確認", "lv1", "聞き手に反応あり。発言の段階は低い。原因は決めつけない"],
  ask_external: ["同時反応", "", "A・B両方が同時に反応。外部要因の可能性"],
};
const ANSWERS = [["discomfort", "不快だった"], ["no_discomfort", "不快ではない"], ["unsure", "分からない"]];

function reactionText(r) {
  const parts = [r.gsr_z != null ? `${r.person}: GSR反応 z=${r.gsr_z}` : `${r.person}: 脈が普段より高い（GSRの反応なし）`];
  if (r.gsr_recovery_s != null) parts.push(`回復 ${r.gsr_recovery_s}秒`);
  if (r.hr_delta_bpm != null) parts.push(`脈 ${r.hr_delta_bpm >= 0 ? "+" : ""}${r.hr_delta_bpm}bpm/1分`);
  if (r.hr_z != null) parts.push(`普段の脈との差 z=${r.hr_z}`);
  if (r.hr_recovery_s != null) parts.push(`脈の回復 ${r.hr_recovery_s}秒`);
  if (r.quality.includes("ppg_poor")) parts.push("脈は測定不良");
  return parts.join(" / ");
}

function selfReportControl(key, by) {
  const box = document.createElement("span");
  box.className = "self-report";
  const entry = review.data.self_report?.[key];
  const current = entry?.answer;
  const label = document.createElement("span");
  label.textContent = `${by}さんの評価:`;
  box.append(label);
  for (const [value, text] of ANSWERS) {
    const b = document.createElement("button");
    b.className = `ghost small${current === value ? " chosen" : ""}`;
    b.textContent = text;
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      saveSelfReport(key, current === value ? null : value, by, entry?.note);
    });
    box.append(b);
  }
  const note = document.createElement("input");
  note.placeholder = "メモ（任意・評価を選んでから）";
  note.maxLength = 500;
  note.value = entry?.note || "";
  note.disabled = !current;
  note.addEventListener("click", (e) => e.stopPropagation());
  note.addEventListener("change", () => saveSelfReport(key, current, by, note.value.trim() || null));
  const pick = document.createElement("label");
  pick.className = "pick";
  const cb = document.createElement("input");
  cb.type = "checkbox";
  cb.checked = exportSelection.has(key);
  cb.addEventListener("click", (e) => e.stopPropagation());
  cb.addEventListener("change", () => {
    cb.checked ? exportSelection.add(key) : exportSelection.delete(key);
    $("export-count").textContent = exportSelection.size;
  });
  pick.addEventListener("click", (e) => e.stopPropagation());
  pick.append(cb, " 相談用に含める");
  box.append(note, pick);
  return box;
}

async function saveSelfReport(key, answer, by, note) {
  try {
    review.data.self_report = await api(
      "PUT", `/api/sessions/${encodeURIComponent(review.id)}/self-report/${encodeURIComponent(key)}`,
      { answer, by, note: note || null });
    renderTranscript();
  } catch (err) {
    $("job").textContent = `評価の保存に失敗: ${err.message}`;
  }
}

function segmentBadges(seg, row, j, transcript) {
  const badges = document.createElement("span");
  badges.className = "badges";
  if (row?.category) {
    const [label, cls, title] = CATEGORY[row.category];
    badges.append(badge(label, `cat ${cls}`, title));
  }
  if (seg.loud_db != null && seg.loud_db >= transcript.loud_threshold_db) {
    badges.append(badge(`大声 +${seg.loud_db}dB`, "loud", "同じ話者の普段の声との差"));
  }
  if (seg.overlap) badges.append(badge("重なり", "", "他の話者と発言が重なっている"));
  if (j) {
    if (row?.display_level != null && row.display_level !== j.level) {
      badges.append(badge(`AI L${j.level} → 優先度${row.display_level}`, `lv${row.display_level}`,
        "AIの段階（発言の内容）に、聞き手だけの身体の反応で+1した表示上の優先度。AIの段階そのものは変えていない"));
    } else {
      badges.append(badge(`L${j.level}`, `lv${j.level}`, "rubric v1 の段階（0〜3）"));
    }
    for (const t of j.types) badges.append(badge(TYPE_LABELS[t] || t));
  }
  return badges;
}

function segmentDetails(row, j) {
  const details = [];
  if (j && j.level > 0 && j.reason) details.push(`AI: ${j.reason}`);
  for (const r of row?.reactions || []) details.push(`生体: ${reactionText(r)}${r.simultaneous ? "（同時反応）" : ""}`);
  for (const n of row?.notes || []) details.push(`注: ${n}`);
  return details.map((d) => {
    const span = document.createElement("span");
    span.className = "reason";
    span.textContent = d;
    return span;
  });
}

function renderTranscript() {
  const ol = $("transcript");
  ol.replaceChildren();
  const transcript = review.data.transcript;
  const hideAi = $("hide-ai").checked;
  const judged = new Map((review.data.analysis?.items || []).map((i) => [i.segment_id, i]));
  const fused = new Map((review.data.candidates?.rows || []).map((r) => [r.segment_id, r]));
  for (const seg of transcript?.segments || []) {
    const li = document.createElement("li");
    const time = document.createElement("time");
    time.textContent = fmtClock(seg.start_ms);
    const sel = document.createElement("select");
    for (const [v, label] of [["", "話者?"], ["A", "A"], ["B", "B"]]) sel.add(new Option(label, v));
    sel.value = seg.speaker || "";
    sel.title = seg.speaker_source === "auto" ? "自動推定" : "手動設定";
    sel.addEventListener("click", (e) => e.stopPropagation());
    sel.addEventListener("change", () => setSpeaker(seg.id, sel.value || null));
    const text = document.createElement("span");
    text.className = "text";
    text.textContent = seg.text;
    const row = fused.get(seg.id);
    const j = judged.get(seg.id);
    const badges = hideAi ? document.createElement("span") : segmentBadges(seg, row, j, transcript);
    li.append(time, sel, text, badges);
    if (!hideAi) li.append(...segmentDetails(row, j));
    const listener = row?.listener || (seg.speaker ? { A: "B", B: "A" }[seg.speaker] : null);
    if (listener) li.append(selfReportControl(`seg:${seg.id}`, listener));
    li.classList.toggle("candidate", !hideAi && ["priority", "audio_only"].includes(row?.category));
    li.addEventListener("click", () => seek(seg.start_ms));
    ol.append(li);
  }
  if (!ol.children.length) {
    const li = document.createElement("li");
    li.textContent = "まだ文字起こしがありません。";
    ol.append(li);
  }
  renderUnlinked(hideAi);
}

function renderUnlinked(hideAi) {
  const ul = $("unlinked");
  ul.replaceChildren();
  const items = hideAi ? [] : review.data.candidates?.unlinked_reactions || [];
  $("unlinked-wrap").hidden = items.length === 0;
  for (const r of items) {
    const li = document.createElement("li");
    const time = document.createElement("time");
    time.textContent = fmtClock(r.t_ms);
    const text = document.createElement("span");
    text.className = "text";
    text.textContent = `${reactionText(r)}${r.simultaneous ? "（A・B同時: 外部要因の可能性）" : ""}`;
    li.append(time, text, selfReportControl(`rx:${r.person}:${r.t_ms}`, r.person));
    li.addEventListener("click", () => seek(r.t_ms - 3000));
    ul.append(li);
  }
}

async function setSpeaker(segId, speaker) {
  try {
    review.data.transcript = await api(
      "PUT", `/api/sessions/${encodeURIComponent(review.id)}/transcript/${segId}`, { speaker });
  } catch (err) {
    $("job").textContent = `話者の保存に失敗: ${err.message}`;
  }
}

const JOB_NAMES = { transcribe: "文字起こし", classify: "AI判定" };
const STATE_NAMES = { running: "実行中…", done: "完了", error: "失敗" };

function renderJobs(jobs) {
  const parts = [];
  for (const [kind, job] of Object.entries(jobs || {})) {
    if (!job) continue;
    let s = `${JOB_NAMES[kind]}: ${STATE_NAMES[job.state] || job.state}`;
    if (job.error) s += ` (${job.error})`;
    if (kind === "transcribe" && job.diarization && !job.diarization.engine) s += "（話者分離なし）";
    if (kind === "classify" && job.state === "done") s += `（候補 ${job.candidates}件）`;
    parts.push(s);
  }
  $("job").textContent = parts.join(" / ");
}

async function runJob(kind) {
  const id = review.id;
  try {
    await api("POST", `/api/sessions/${encodeURIComponent(id)}/${kind}`);
  } catch (err) {
    $("job").textContent = `${JOB_NAMES[kind]}を開始できません: ${err.message}`;
    return;
  }
  const poll = setInterval(async () => {
    const data = await api("GET", `/api/sessions/${encodeURIComponent(id)}/timeline`).catch(() => null);
    if (!data || review?.id !== id) return;
    renderJobs(data.jobs);
    if (data.jobs[kind]?.state !== "running") {
      clearInterval(poll);
      review.data = data;
      renderTranscript();
      drawReview();
    }
  }, JOB_POLL_MS);
}

$("transcribe").addEventListener("click", () => runJob("transcribe"));
$("classify").addEventListener("click", () => runJob("classify"));
$("swap").addEventListener("click", async () => {
  try {
    review.data.transcript = await api("POST", `/api/sessions/${encodeURIComponent(review.id)}/transcript/swap-speakers`);
    renderTranscript();
  } catch (err) {
    $("job").textContent = `入れ替えに失敗: ${err.message}`;
  }
});

$("session-list").addEventListener("change", (e) => openReview(e.target.value).catch((err) => {
  $("review-meta").textContent = `読み込み失敗: ${err.message}`;
}));
$("refresh").addEventListener("click", () => loadSessionList($("session-list").value));
$("audio").addEventListener("timeupdate", drawReview);
$("hide-ai").addEventListener("change", () => { if (review) { renderTranscript(); drawReview(); } });
document.querySelectorAll("#review-charts canvas").forEach((c) =>
  c.addEventListener("click", (e) => review && seek((e.offsetX / c.clientWidth) * review.tMax)));
window.addEventListener("resize", drawReview);

// ---------- websocket -----------------------------------------------------
function connect() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/ui`);
  ws.onopen = () => { $("conn").textContent = "server: 接続中"; $("conn").className = "pill on"; };
  ws.onclose = () => {
    $("conn").textContent = "server: 切断（再接続中）";
    $("conn").className = "pill off";
    setTimeout(connect, 1500);
  };
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.kind === "samples") pushLive(msg);
    if (msg.kind === "live") renderLed(msg);
    if (msg.kind === "status") {
      serverNow = msg.now_unix_ms;
      Object.values(msg.devices).forEach(renderDevice);
      renderSession(msg.session);
      renderLed(msg.live);
    }
  };
}

DEVICES.forEach((d) => renderDevice({ device_id: d, rates_hz: {}, seq_resets: 0, missing: 0 }));
setInterval(renderLive, 1000 / LIVE_FPS);
loadSessionList().catch(() => {});
connect();

$("export-btn").addEventListener("click", async () => {
  if (!review) return;
  const by = $("export-by").value;
  const scenes = [...exportSelection].filter((k) => !k.startsWith("rx:") || k.startsWith(`rx:${by}:`));
  const skipped = exportSelection.size - scenes.length;
  if (!scenes.length) {
    $("export-msg").textContent = "書き出す場面を選んでください（相手の生体反応は書き出せません）";
    return;
  }
  try {
    const res = await fetch(`/api/sessions/${encodeURIComponent(review.id)}/export`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        by, scenes, include_audio: $("export-audio").checked, include_ai: $("export-ai").checked,
      }),
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `HTTP ${res.status}`);
    const blob = await res.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${review.id}-${by}-record.html`;
    a.click();
    URL.revokeObjectURL(a.href);
    $("export-msg").textContent = `書き出しました（${scenes.length}場面${skipped ? `、相手の反応${skipped}件は除外` : ""}）。開いて内容を確認してから使ってください。`;
  } catch (err) {
    $("export-msg").textContent = `書き出せません: ${err.message}`;
  }
});
