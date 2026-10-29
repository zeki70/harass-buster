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
    });
    $("consent").checked = false;
    $("start").disabled = true;
  } catch (err) {
    $("session-msg").textContent = `開始できません: ${err.message}`;
  }
});

$("stop").addEventListener("click", async () => {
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

// ---------- review --------------------------------------------------------
let review = null; // { id, data, tMax }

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
  $("review").hidden = false;
  const audio = m.audio;
  $("review-meta").textContent =
    `長さ ${fmtClock(tMax)} / 音声: ${audio ? `${audio.duration_s}s (${audio.input_device || "?"})` : "なし"}` +
    (audio && audio.error ? ` / 録音エラー: ${audio.error}` : "");
  $("audio").hidden = !audio;
  if (audio) $("audio").src = `/api/sessions/${encodeURIComponent(id)}/audio`;
  $("transcribe").disabled = !audio;
  renderTranscript();
  renderJob(data.transcription_job);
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
    drawSeries($(`rev-${d}-gsr`), dev.gsr.t, dev.gsr.adc, 0, review.tMax, color, { marks, cursor });
    drawSeries($(`rev-${d}-ppg`), dev.ppg.t, dev.ppg.ir, 0, review.tMax, color, { marks, cursor });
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

function renderTranscript() {
  const ol = $("transcript");
  ol.replaceChildren();
  for (const seg of review.data.transcript?.segments || []) {
    const li = document.createElement("li");
    const time = document.createElement("time");
    time.textContent = fmtClock(seg.start_ms);
    const sel = document.createElement("select");
    for (const [v, label] of [["", "話者?"], ["A", "A"], ["B", "B"]]) sel.add(new Option(label, v));
    sel.value = seg.speaker || "";
    sel.addEventListener("click", (e) => e.stopPropagation());
    sel.addEventListener("change", () => setSpeaker(seg.id, sel.value || null));
    const text = document.createElement("span");
    text.className = "text";
    text.textContent = seg.text;
    li.append(time, sel, text);
    li.addEventListener("click", () => seek(seg.start_ms));
    ol.append(li);
  }
  if (!ol.children.length) {
    const li = document.createElement("li");
    li.textContent = "まだ文字起こしがありません。";
    ol.append(li);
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

function renderJob(job) {
  const labels = { running: "文字起こし中…（初回はモデルのダウンロードあり）", done: "完了", error: "失敗" };
  $("job").textContent = job ? `${labels[job.state] || job.state}${job.error ? `: ${job.error}` : ""}` : "";
}

$("transcribe").addEventListener("click", async () => {
  const id = review.id;
  try {
    renderJob(await api("POST", `/api/sessions/${encodeURIComponent(id)}/transcribe`));
  } catch (err) {
    $("job").textContent = `開始できません: ${err.message}`;
    return;
  }
  const poll = setInterval(async () => {
    const data = await api("GET", `/api/sessions/${encodeURIComponent(id)}/timeline`).catch(() => null);
    if (!data || review?.id !== id) return;
    renderJob(data.transcription_job);
    if (data.transcription_job?.state !== "running") {
      clearInterval(poll);
      review.data = data;
      renderTranscript();
      drawReview();
    }
  }, JOB_POLL_MS);
});

$("session-list").addEventListener("change", (e) => openReview(e.target.value).catch((err) => {
  $("review-meta").textContent = `読み込み失敗: ${err.message}`;
}));
$("refresh").addEventListener("click", () => loadSessionList($("session-list").value));
$("audio").addEventListener("timeupdate", drawReview);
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
    if (msg.kind === "status") {
      serverNow = msg.now_unix_ms;
      Object.values(msg.devices).forEach(renderDevice);
      renderSession(msg.session);
    }
  };
}

DEVICES.forEach((d) => renderDevice({ device_id: d, rates_hz: {}, seq_resets: 0, missing: 0 }));
setInterval(renderLive, 1000 / LIVE_FPS);
loadSessionList().catch(() => {});
connect();
