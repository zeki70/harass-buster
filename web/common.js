"use strict";
// Shared by the operator screen (app.js) and each person's own screen (me.js).

const DEVICES = ["A", "B"];
const $ = (id) => document.getElementById(id);

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function fmtClock(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

async function api(method, path, body, headers = {}) {
  const res = await fetch(path, {
    method,
    headers: { ...(body ? { "Content-Type": "application/json" } : {}), ...headers },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : `HTTP ${res.status}`);
  return data;
}

function badge(text, cls, title) {
  const b = document.createElement("span");
  b.className = `badge ${cls || ""}`;
  b.textContent = text;
  if (title) b.title = title;
  return b;
}

function wsUrl(path) {
  return `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}${path}`;
}

function fmtFlag(value, goodWhenTrue, yes, no) {
  if (value == null) return `<span class="warn">未取得</span>`;
  const good = value === goodWhenTrue;
  return `<span class="${good ? "ok" : "bad"}">${value ? yes : no}</span>`;
}

// Link quality only (rates, loss, contact). No signal values: the operator screen may be seen by both.
function renderDeviceCard(el, d, title) {
  const rate = (k) => (d.rates_hz?.[k] == null ? "–" : `${d.rates_hz[k]} Hz`);
  const loss = d.loss_ratio == null ? "–" : `${(d.loss_ratio * 100).toFixed(1)}% (${d.missing})`;
  el.innerHTML = `
    <h3>${escapeHtml(title)}
      <span class="pill ${d.connected_recently ? "on" : "off"}">${d.connected_recently ? "受信中" : "未受信"}</span></h3>
    <dl>
      <dt>GSR / PPG</dt><dd>${rate("gsr")} / ${rate("ppg")}</dd>
      <dt>欠損</dt><dd>${loss}</dd>
      <dt>再起動</dt><dd>${d.seq_resets ?? 0}</dd>
      <dt>PPG指接触</dt><dd>${fmtFlag(d.ppg_contact, true, "あり", "なし?")}</dd>
      <dt>GSR飽和</dt><dd>${fmtFlag(d.gsr_saturated, false, "飽和?", "正常範囲")}</dd>
      <dt>最終status</dt><dd>${d.last_status ? escapeHtml(d.last_status) : "–"}</dd>
    </dl>`;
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
  if (!ts || ts.length < 2) {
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
