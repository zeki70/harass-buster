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

const BREAK_GAP_MS = 1500; // a longer time step means no data in between: do not draw a line across it

function usable(v, opts) {
  return v != null && !Number.isNaN(v) && (opts.minValid == null || v >= opts.minValid);
}

// opts: marks, cursor, events, bands (orange), gaps (grey: not measured), minValid (drop values below)
function drawSeries(canvas, ts, vs, tMin, tMax, color, opts = {}) {
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (canvas.width !== w * dpr) { canvas.width = w * dpr; canvas.height = h * dpr; }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const xOf = (t) => ((t - tMin) / (tMax - tMin)) * w;
  for (const [a, b] of opts.gaps || []) {
    ctx.fillStyle = cssVar("--gap");
    ctx.fillRect(xOf(a), 0, Math.max(2, xOf(b) - xOf(a)), h);
  }
  for (const [a, b] of opts.bands || []) {
    ctx.fillStyle = cssVar("--band");
    ctx.fillRect(xOf(a), 0, Math.max(2, xOf(b) - xOf(a)), h);
  }
  for (const m of opts.marks || []) {
    ctx.fillStyle = cssVar("--line");
    ctx.fillRect(xOf(m), 0, 1, h);
  }
  ctx.fillStyle = cssVar("--muted");
  ctx.font = "11px system-ui";
  ctx.fillText(canvas.dataset.label, 6, 13);
  let lo = Infinity, hi = -Infinity;
  for (let i = 0; i < (vs || []).length; i++) {
    if (ts[i] >= tMin && usable(vs[i], opts)) { lo = Math.min(lo, vs[i]); hi = Math.max(hi, vs[i]); }
  }
  if (lo === Infinity) {
    ctx.fillText("データなし", w / 2 - 24, h / 2);
  } else {
    if (hi - lo < 1) { hi += 1; lo -= 1; }
    const pad = 16;
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    let prevT = null;
    for (let i = 0; i < ts.length; i++) {
      if (ts[i] < tMin || !usable(vs[i], opts)) { prevT = null; continue; }
      const x = xOf(ts[i]);
      const y = pad + (1 - (vs[i] - lo) / (hi - lo)) * (h - pad - 4);
      const joined = prevT != null && ts[i] - prevT <= BREAK_GAP_MS;
      joined ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      prevT = ts[i];
    }
    ctx.stroke();
    ctx.fillStyle = cssVar("--muted");
    ctx.fillText(`${Math.round(lo)}–${Math.round(hi)}${opts.unit ? ` ${opts.unit}` : ""}`, w - 110, 13);
  }
  for (const ev of opts.events || []) {
    // a number, or {t, linked}: purple when tied to an utterance, red when not
    const x = xOf(typeof ev === "number" ? ev : ev.t);
    ctx.fillStyle = cssVar(ev?.linked ? "--body" : "--bad");
    ctx.beginPath();
    ctx.moveTo(x, h - 2); ctx.lineTo(x - 5, h - 10); ctx.lineTo(x + 5, h - 10);
    ctx.fill();
  }
  if (opts.cursor != null) {
    ctx.fillStyle = cssVar("--cursor");
    ctx.fillRect(xOf(opts.cursor), 0, 2, h);
  }
}

// The pulse chart: bpm computed on the server when available, else the raw PPG without no-contact values.
const PPG_NO_CONTACT_IR = 50_000; // server/stats.py PPG_FINGER_OFF_IR

function pulseSeries(candidates, person, device) {
  const hr = candidates?.hr_series?.[person];
  if (hr && hr.bpm.some((v) => v != null)) return { t: hr.t, v: hr.bpm, label: "脈拍", unit: "bpm", minValid: null };
  return { t: device?.ppg?.t || [], v: device?.ppg?.ir || [], label: "PPG IR", unit: "", minValid: PPG_NO_CONTACT_IR };
}


// ---------- how the body data changed one utterance's result ------------------------------------
// raised: the listener's reaction raised the display priority; only: shown because of a reaction alone;
// unmeasured: no usable signal, so "no reaction" means nothing; reacted: a reaction, no change.
function bodyEffect(row) {
  if (!row) return null;
  const own = (row.reactions || []).filter((r) => r.person === row.listener);
  if (row.level != null && row.display_level != null && row.display_level > row.level) {
    return { kind: "raised", label: `身体の反応で優先度 ${row.level}→${row.display_level}`,
      title: "聞き手の身体の反応で、表示の優先度を1つ上げた。AIの段階そのものは変えていない" };
  }
  if (row.category === "ask") {
    return { kind: "only", label: "身体の反応だけで候補に",
      title: "発言の段階は低いが、聞き手に反応があったので振り返りの候補にした。原因は決めつけない" };
  }
  if (row.listener_measured === false) {
    return { kind: "unmeasured", label: "測れていない",
      title: "この発言の間、聞き手のセンサーの値がほとんどない。反応がなかったのではなく、分からない" };
  }
  if (own.length) {
    return { kind: "reacted", label: "反応あり（扱いは変わらず）", title: "反応はあったが、表示の優先度は変わっていない" };
  }
  return null;
}

function bodyEffectBadge(row) {
  const e = bodyEffect(row);
  return e ? badge(e.label, `body ${e.kind}`, e.title) : null;
}

function bodyHeadline(s) {
  if (!s) return "身体のデータがないので、結果は言葉と言い方だけで決まっています。";
  const changed = (s.raised_by_body || 0) + (s.ask_by_body || 0);
  if (changed > 0) return `身体のデータで、${changed}件の発言の扱いが変わりました（優先度が上がった ${s.raised_by_body}件、反応だけで候補になった ${s.ask_by_body}件）。`;
  if ((s.reactions_linked || 0) > 0) return `反応は${s.reactions_linked}件ありましたが、扱いが変わった発言はありません。`;
  return "この記録では、身体のデータで扱いが変わった発言はありません（基準を超える反応がなかったため）。結果は言葉と言い方だけで決まっています。";
}

function statCard(value, label, kind) {
  const div = document.createElement("div");
  div.className = `stat ${kind || ""}`;
  const b = document.createElement("b");
  b.textContent = value;
  const span = document.createElement("span");
  span.textContent = label;
  div.append(b, span);
  return div;
}

// What the body data did in this session (server/analysis/body_summary.py), as plain sentences.
function bodySummaryLines(s) {
  if (!s) return ["身体のデータがないため、この人の反応は結果に使っていません。"];
  const pct = (x) => (x == null ? "?" : `${Math.round(x * 100)}%`);
  const lines = [
    `測れていた時間: GSR ${pct(s.measured_ratio)}、脈の指の接触 ${pct(s.ppg_contact_ratio)}（灰色の区間は測れていないので解析から外しています）`,
    `聞いた発言 ${s.utterances_heard}件のうち、センサーの値がほとんどなく反応が分からないもの ${s.utterances_unmeasured}件`,
    `発言に結び付いた反応 ${s.reactions_linked}件、発言と対応しない反応 ${s.reactions_unlinked}件、値が戻った直後で無視した反応 ${s.reactions_ignored_after_gap}件`,
    `身体の反応で表示の優先度が上がった発言 ${s.raised_by_body}件（うち段階1から「振り返り優先」 ${s.promoted_by_body}件）、反応だけで「気になれば確認」になった発言 ${s.ask_by_body}件`,
    `普段より高い状態が続いた区間 ${s.raised_periods}件`,
  ];
  if (s.gsr_trend) {
    lines.push(`GSRの全体の傾向: 最初 ${s.gsr_trend.start_adc} → 最後 ${s.gsr_trend.end_adc}（${s.gsr_trend.delta_adc >= 0 ? "+" : ""}${s.gsr_trend.delta_adc}）。${s.gsr_trend.direction}。ゆっくりした変化は「反応」には数えず、普段との比較にだけ使います`);
  }
  if (s.usual?.hr_median_bpm != null) {
    lines.push(`普段の基準（${s.usual.reference === "rest" ? "安静区間" : "この記録全体"}）: 脈 ${s.usual.hr_median_bpm} bpm`);
  }
  lines.push("AIの段階そのものは身体のデータで変えていません。反応がないことで候補から外すこともしていません。");
  return lines;
}

function renderBodySummary(el, summary, title) {
  const h = document.createElement("h4");
  h.textContent = title;
  const headline = document.createElement("p");
  headline.className = "headline";
  headline.textContent = bodyHeadline(summary);
  const stats = document.createElement("div");
  stats.className = "stats";
  if (summary) {
    const pct = summary.measured_ratio == null ? "?" : `${Math.round(summary.measured_ratio * 100)}%`;
    stats.append(
      statCard((summary.raised_by_body || 0) + (summary.ask_by_body || 0), "身体で扱いが変わった発言", "changed"),
      statCard(summary.reactions_linked ?? 0, "発言に結び付いた反応", ""),
      statCard(summary.utterances_unmeasured ?? 0, "測れていない発言", "unmeasured"),
      statCard(pct, "測れていた時間（GSR）", ""),
    );
  }
  const details = document.createElement("details");
  const summaryEl = document.createElement("summary");
  summaryEl.textContent = "くわしく";
  const ul = document.createElement("ul");
  for (const line of bodySummaryLines(summary)) {
    const li = document.createElement("li");
    li.textContent = line;
    ul.append(li);
  }
  details.append(summaryEl, ul);
  el.replaceChildren(h, headline, stats, details);
}
