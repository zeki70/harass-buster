"use strict";
// Hardware debug screen. Device text is always set with textContent, never as HTML.

const DEVICES = ["A", "B"];
const MAX_ROWS = 500;
const MAX_NOTABLE_ROWS = 300;
const ROUTINE_TYPES = new Set(["gsr", "ppg", "empty"]);
const MAX_POINTS = 300;
const RENDER_MS = 250;
const STATUS_MS = 1000;
const RECONNECT_MS = 1500;
const COMMON_KEYS = new Set(["type", "seq", "device_ms"]);
const LINK_WORDS = { connected: "接続", disconnected: "切断", refused: "接続を拒否" };
const SENSOR_TYPES = ["gsr", "ppg", "status"];

const $ = (id) => document.getElementById(id);
const emptyDevice = () => ({ boot: "–", fw: "–", gsr: "–", ir: "–", red: "–", gsrTrace: [], irTrace: [] });

let rows = [];
let dirty = false;
let frozen = false;
let selected = null;
let latest = Object.fromEntries(DEVICES.map((d) => [d, emptyDevice()]));

// ---------- device cards ----------------------------------------------------
function buildCard(device) {
  const card = $(`dbg-${device}`);
  card.innerHTML = `
    <h3>端末 ${device} <span class="pill off" data-f="state">未接続</span></h3>
    <dl>
      <dt>boot_id</dt><dd data-f="boot">–</dd>
      <dt>fw</dt><dd data-f="fw">–</dd>
      <dt>レート</dt><dd data-f="rates">–</dd>
      <dt>欠損</dt><dd data-f="loss">–</dd>
      <dt>再起動</dt><dd data-f="resets">–</dd>
      <dt>接触</dt><dd data-f="contact">–</dd>
      <dt>最後のstatus</dt><dd data-f="status">–</dd>
    </dl>
    <p class="debug-note" data-f="note" hidden></p>
    <div>
      <div class="debug-values">
        <div class="debug-value"><small>gsr.adc</small><strong data-f="gsr">–</strong></div>
        <div class="debug-value"><small>ppg.ir</small><strong data-f="ir">–</strong></div>
        <div class="debug-value"><small>ppg.red</small><strong data-f="red">–</strong></div>
      </div>
      <small class="debug-spark-label">gsr.adc</small>
      <canvas class="debug-spark" data-f="gsrTrace"></canvas>
      <small class="debug-spark-label">ppg.ir</small>
      <canvas class="debug-spark" data-f="irTrace"></canvas>
    </div>`;
}

const field = (device, name) => $(`dbg-${device}`).querySelector(`[data-f="${name}"]`);

function setText(device, name, value, className = "") {
  const element = field(device, name);
  element.textContent = value;
  element.className = className;
}

function contactText(summary) {
  const parts = [];
  if (summary.ppg_contact != null) parts.push(summary.ppg_contact ? "指: あり" : "指: なし");
  if (summary.gsr_saturated != null) parts.push(summary.gsr_saturated ? "GSR: 飽和" : "GSR: 正常");
  return parts.join(" / ") || "–";
}

function renderStatus(device, summary) {
  const state = field(device, "state");
  state.textContent = summary.connected_recently ? "受信中" : "未受信";
  state.className = `pill ${summary.connected_recently ? "on" : "off"}`;
  const rates = Object.entries(summary.rates_hz || {}).map(([k, v]) => `${k} ${v ?? "–"} Hz`);
  setText(device, "rates", rates.join(" / ") || "–");
  const ratio = summary.loss_ratio == null ? "–" : `${(summary.loss_ratio * 100).toFixed(2)}%`;
  setText(device, "loss", `${ratio}（${summary.missing ?? 0}件）`, summary.missing ? "warn" : "");
  setText(device, "resets", String(summary.seq_resets ?? 0));
  setText(device, "contact", contactText(summary));
  setText(device, "status", summary.last_status ?? "–", summary.last_status ? "bad" : "");
  if (summary.boot_id) setText(device, "boot", summary.boot_id);
  const note = field(device, "note");
  const counts = summary.counts || {};
  const helloOnly = counts.hello > 0 && !SENSOR_TYPES.some((type) => counts[type]);
  note.hidden = !helloOnly;
  note.textContent = "helloのあと、センサー値もstatusも届いていません。送信側を確認してください。";
}

function drawTrace(canvas, points, color) {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (canvas.width !== width) canvas.width = width;
  if (canvas.height !== height) canvas.height = height;
  const context = canvas.getContext("2d");
  context.clearRect(0, 0, width, height);
  if (points.length < 2) return;
  const low = Math.min(...points);
  const span = Math.max(...points) - low || 1;
  context.strokeStyle = color;
  context.lineWidth = 1.25;
  context.beginPath();
  points.forEach((value, i) => {
    const x = (i / (MAX_POINTS - 1)) * width;
    const y = height - 4 - ((value - low) / span) * (height - 8);
    if (i === 0) context.moveTo(x, y);
    else context.lineTo(x, y);
  });
  context.stroke();
}

function renderLatest() {
  const styles = getComputedStyle(document.documentElement);
  DEVICES.forEach((device) => {
    const value = latest[device];
    ["gsr", "ir", "red"].forEach((name) => setText(device, name, String(value[name])));
    setText(device, "fw", value.fw);
    const color = styles.getPropertyValue(device === "A" ? "--trace-a" : "--trace-b");
    drawTrace(field(device, "gsrTrace"), value.gsrTrace, color);
    drawTrace(field(device, "irTrace"), value.irTrace, color);
  });
}

// ---------- incoming messages -------------------------------------------------
const timeOf = (unixMs) => new Date(unixMs).toLocaleTimeString("ja-JP", { hour12: false });
const append = (list, value) => [...list.slice(-(MAX_POINTS - 1)), value];

function detailOf(record) {
  const rest = Object.fromEntries(Object.entries(record).filter(([k]) => !COMMON_KEYS.has(k)));
  return Object.keys(rest).length ? JSON.stringify(rest) : "";
}

function remember(device, record) {
  const value = latest[device];
  if (record.type === "gsr") {
    latest = { ...latest, [device]: { ...value, gsr: record.adc, gsrTrace: append(value.gsrTrace, record.adc) } };
  } else if (record.type === "ppg") {
    const next = { ...value, ir: record.ir, red: record.red ?? "–", irTrace: append(value.irTrace, record.ir) };
    latest = { ...latest, [device]: next };
  } else if (record.type === "hello") {
    latest = { ...latest, [device]: { ...value, fw: record.fw ?? "–" } };
  }
}

function rowsFrom(message) {
  const base = { time: timeOf(message.recv_unix_ms), device: message.device_id, message, seq: "", deviceMs: "" };
  if (message.kind === "received") {
    const records = message.records.map((r) => ({
      ...base,
      type: r.type,
      seq: r.seq,
      deviceMs: r.device_ms,
      detail: detailOf(r),
      tone: r.type === "status" ? "problem" : "",
    }));
    const notes = message.warnings.map((text) => ({ ...base, type: "規定外", detail: text, tone: "notice", offSpec: true }));
    const empty = { ...base, type: "empty", detail: "空メッセージ（応答の受け取り用）", tone: "" };
    return message.records.length ? [...notes, ...records] : [...notes, empty];
  }
  if (message.kind === "rejected") {
    return [{ ...base, type: "拒否", detail: `${message.error} | ${message.raw}`, tone: "problem" }];
  }
  if (message.kind === "http") {
    const detail = `${message.method} ${message.path} → ${message.status}`;
    return [{ ...base, type: "http", detail, tone: "notice", offSpec: true }];
  }
  const word = LINK_WORDS[message.event] ?? message.event;
  const detail = [word, message.detail].filter(Boolean).join(": ");
  const tone = message.event === "connected" ? "" : message.event === "refused" ? "problem" : "notice";
  return [{ ...base, type: "link", seq: "", deviceMs: "", detail, tone }];
}

const isNotable = (row) => Boolean(row.tone) || !ROUTINE_TYPES.has(row.type);

// Sensor rows fill the log in seconds, so rare rows are trimmed separately or they would vanish.
function trimRows(all) {
  const keep = new Set([
    ...all.filter(isNotable).slice(-MAX_NOTABLE_ROWS),
    ...all.filter((row) => !isNotable(row)).slice(-MAX_ROWS),
  ]);
  return all.filter((row) => keep.has(row));
}

function onMessage(message) {
  if (message.kind === "received") {
    message.records.forEach((record) => remember(message.device_id, record));
  }
  if (!frozen) {
    rows = trimRows([...rows, ...rowsFrom(message)]);
  }
  dirty = true;
}

// ---------- log ---------------------------------------------------------------
function visibleRows() {
  const type = $("f-type").value;
  return rows.filter((row) => {
    const known = DEVICES.includes(row.device);
    if (known && !$(`f-${row.device}`).checked) return false;
    if (type === "problem") return row.tone === "problem" || row.offSpec === true;
    if (row.type === "empty" && type !== "empty" && !$("f-empty").checked) return false;
    return !type || row.type === type;
  });
}

function renderLog() {
  const shown = visibleRows();
  const table = $("log");
  const stick = table.closest(".debug-table");
  const atBottom = stick.scrollHeight - stick.scrollTop - stick.clientHeight < 24;
  const lines = shown.map((row) => {
    const line = document.createElement("tr");
    line.className = `${row.tone}${row.message === selected ? " selected" : ""}`;
    line.addEventListener("pointerdown", () => showRaw(row.message)); // rows are rebuilt often, so a full click can be lost
    [row.time, row.device, row.type, row.seq, row.deviceMs, row.detail].forEach((text) => {
      const cell = document.createElement("td");
      cell.textContent = String(text);
      line.append(cell);
    });
    return line;
  });
  table.replaceChildren(...lines);
  if (atBottom) stick.scrollTop = stick.scrollHeight;
  const problems = rows.filter((row) => row.tone === "problem" || row.offSpec).length;
  $("log-count").textContent = `${shown.length} / ${rows.length} 件、問題・規定外 ${problems} 件${frozen ? "（一時停止中）" : ""}`;
}

function prettyRaw(raw) {
  try {
    return JSON.stringify(JSON.parse(raw), null, 2);
  } catch {
    return raw; // not JSON: show exactly what arrived
  }
}

function rawText(message) {
  const parts = [`[${message.kind}] ${timeOf(message.recv_unix_ms)} 端末 ${message.device_id}`];
  if (message.error) parts.push(`拒否の理由: ${message.error}`);
  if (message.warnings?.length) parts.push(`規定外:\n${message.warnings.map((w) => `  - ${w}`).join("\n")}`);
  if (message.raw != null) parts.push(`届いた内容:\n${prettyRaw(message.raw)}`);
  if (message.reply) parts.push(`サーバーの応答:\n${JSON.stringify(message.reply)}`);
  if (message.raw == null) parts.push(JSON.stringify(message, null, 2));
  return parts.join("\n\n");
}

function showRaw(message) {
  selected = message;
  $("raw").textContent = rawText(message);
  renderLog();
}

function renderTick() {
  if (!dirty) return;
  dirty = false;
  renderLatest();
  renderLog();
}

// ---------- session and status --------------------------------------------------
async function pollStatus() {
  try {
    const response = await fetch("api/status");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const status = await response.json();
    $("session-warning").hidden = status.session == null;
    DEVICES.forEach((device) => renderStatus(device, status.devices[device]));
  } catch (error) {
    console.warn("status request failed", error);
    $("conn").textContent = "server: 応答なし";
    $("conn").className = "pill off";
  }
}

function connect() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${scheme}://${location.host}/ws/debug`);
  socket.onopen = () => { $("conn").textContent = "server: 接続中"; $("conn").className = "pill on"; };
  socket.onclose = (event) => {
    $("conn").className = "pill off";
    if (event.code === 4403) {
      // off unless the server was started with --debug: this screen shows both people's raw values
      $("conn").textContent = "デバッグ画面は無効（サーバーを --debug 付きで起動）";
      return;
    }
    $("conn").textContent = "server: 切断（再接続中）";
    setTimeout(connect, RECONNECT_MS);
  };
  socket.onmessage = (event) => onMessage(JSON.parse(event.data));
}

// ---------- controls --------------------------------------------------------------
async function copyRows() {
  const text = visibleRows()
    .map((row) => [row.time, row.device, row.type, row.seq, row.deviceMs, row.detail].join("\t"))
    .join("\n");
  const button = $("copy");
  try {
    await navigator.clipboard.writeText(text);
    button.textContent = "コピーしました";
  } catch (error) {
    // The clipboard needs https or localhost, so a member's laptop falls back to a manual copy.
    console.warn("clipboard unavailable", error);
    window.prompt("コピーしてください", text);
    return;
  }
  setTimeout(() => { button.textContent = "表示中をコピー"; }, 1500);
}

function bindControls() {
  ["f-A", "f-B", "f-empty", "f-type"].forEach((id) => $(id).addEventListener("change", renderLog));
  $("pause").addEventListener("click", () => {
    frozen = !frozen;
    $("pause").textContent = frozen ? "再開" : "一時停止";
    renderLog();
  });
  $("clear").addEventListener("click", () => { rows = []; renderLog(); });
  $("copy").addEventListener("click", copyRows);
}

DEVICES.forEach(buildCard);
bindControls();
connect();
pollStatus();
setInterval(pollStatus, STATUS_MS);
setInterval(renderTick, RENDER_MS);
