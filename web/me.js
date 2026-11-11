"use strict";
// One participant's own screen. Every request carries that person's token, and the server returns
// only their own body data and answers (server/person_view.py). The other person's data never arrives here.

const LIVE_WINDOW_MS = 30_000;
const LIVE_FPS = 10;
const TOKEN_KEY = (p) => `hb-token-${p}`;

const ME = { person: null, token: null };
const RELEASE_POLL_MS = 3000;
const SESSION_LIST_POLL_MS = 5000;
let releasePoll = null;
let review = null; // { id, data, tMax }
const exportSelection = new Set();

function meHeaders() {
  return { "X-Person-Token": ME.token };
}

function meApi(method, path, body) {
  return api(method, `/api/me/${ME.person}${path}`, body, meHeaders());
}

async function meFetch(path, body) {
  const res = await fetch(`/api/me/${ME.person}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...meHeaders() },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `HTTP ${res.status}`);
  return res;
}

function sessionPath(suffix = "") {
  return `/sessions/${encodeURIComponent(review.id)}${suffix}`;
}

function otherPerson() {
  return ME.person === "A" ? "B" : "A";
}

function myColor() {
  return cssVar(ME.person === "A" ? "--trace-a" : "--trace-b");
}

// ---------- login -----------------------------------------------------------
function storedToken(person) {
  try { return sessionStorage.getItem(TOKEN_KEY(person)) || ""; } catch { return ""; }
}

function storeToken(person, token) {
  try { token ? sessionStorage.setItem(TOKEN_KEY(person), token) : sessionStorage.removeItem(TOKEN_KEY(person)); } catch { /* blocked */ }
}

async function enter(person, token) {
  ME.person = person;
  ME.token = token;
  try {
    const info = await meApi("GET", "/check");
    storeToken(person, token);
    $("login").hidden = true;
    $("app").hidden = false;
    $("logout").hidden = !token; // demo mode has nothing to forget
    $("who").textContent = `${person}さんの画面`;
    document.title = `harass-buster ${person}さん`;
    if (typeof setDeskAvailable === "function") setDeskAvailable(info.desk_available); // consult.js
    await loadSessionList();
    // new sessions (e.g. a fresh demo copy) appear without pressing 更新
    setInterval(() => loadSessionList($("session-list").value).catch(() => {}), SESSION_LIST_POLL_MS);
    connect();
  } catch (err) {
    ME.person = ME.token = null;
    $("login-msg").textContent = `開けません: ${err.message}`;
  }
}

$("enter").addEventListener("click", () => enter($("person").value, $("token").value.trim()));
$("token").addEventListener("keydown", (e) => { if (e.key === "Enter") $("enter").click(); });
$("logout").addEventListener("click", () => { storeToken(ME.person, null); location.href = `me.html?person=${ME.person}`; });

// ---------- live (own device only) -------------------------------------------
const live = { gsr: { t: [], v: [] }, ppg: { t: [], v: [] } };
let liveShown = false;
let serverNow = Date.now();
let socket = null;

function pushLive(msg) {
  for (const kind of ["gsr", "ppg"]) {
    const buf = live[kind];
    for (const [t, v] of msg[kind]) { buf.t.push(t); buf.v.push(v); }
    const cutoff = buf.t[buf.t.length - 1] - LIVE_WINDOW_MS;
    let drop = 0;
    while (drop < buf.t.length && buf.t[drop] < cutoff) drop++;
    if (drop) { buf.t.splice(0, drop); buf.v.splice(0, drop); }
  }
}

function renderLive() {
  if (liveShown && ME.person) {
    const tMax = serverNow, tMin = tMax - LIVE_WINDOW_MS;
    drawSeries($("live-gsr"), live.gsr.t, live.gsr.v, tMin, tMax, myColor());
    drawSeries($("live-ppg"), live.ppg.t, live.ppg.v, tMin, tMax, myColor());
  }
  serverNow += 1000 / LIVE_FPS;
}

$("toggle-live").addEventListener("click", () => {
  liveShown = !liveShown;
  $("live").hidden = !liveShown;
  $("toggle-live").textContent = liveShown ? "波形を隠す" : "波形を表示";
});

function connect() {
  socket = new WebSocket(wsUrl(`/ws/me/${ME.person}?token=${encodeURIComponent(ME.token)}`));
  socket.onopen = () => { $("conn").textContent = "接続中"; $("conn").className = "pill on"; };
  socket.onclose = (ev) => {
    $("conn").textContent = ev.code === 4401 ? "トークンが違います" : "切断（再接続中）";
    $("conn").className = "pill off";
    if (ev.code !== 4401) setTimeout(connect, 1500);
  };
  socket.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.kind === "samples" && msg.device_id === ME.person) pushLive(msg);
    if (msg.kind === "status") {
      serverNow = msg.now_unix_ms;
      renderDeviceCard($("dev-me"), msg.device, `端末 ${ME.person}`);
      $("session-state").textContent = msg.session ? `記録中 ${fmtClock(msg.session.elapsed_ms)}` : "記録していません";
    }
  };
}

// ---------- review ------------------------------------------------------------
async function loadSessionList(select) {
  const list = await meApi("GET", "/sessions");
  const sel = $("session-list");
  sel.replaceChildren(new Option("セッションを選択", ""));
  for (const m of list) {
    if (m.stop_unix_ms) sel.add(new Option(m.session_id, m.session_id));
  }
  if (select) sel.value = select;
}

function waitForRelease(id) {
  clearInterval(releasePoll);
  releasePoll = setInterval(async () => {
    if (review?.id !== id) { clearInterval(releasePoll); return; }
    const data = await meApi("GET", `/sessions/${encodeURIComponent(id)}/timeline`).catch(() => null);
    if (data?.released) {
      clearInterval(releasePoll);
      openReview(id);
    }
  }, RELEASE_POLL_MS);
}

async function openReview(id) {
  clearInterval(releasePoll);
  if (!id) { $("review").hidden = true; review = null; return; }
  const data = await meApi("GET", `/sessions/${encodeURIComponent(id)}/timeline`);
  const m = data.manifest;
  const tMax = Math.max(1000, (m.stop_unix_ms || Date.now()) - m.start_unix_ms);
  review = { id, data, tMax };
  exportSelection.clear();
  $("export-count").textContent = 0;
  $("review").hidden = false;
  const audio = m.audio;
  const profile = data.candidates?.profiles?.[ME.person];
  const role = m.roles?.[ME.person];
  $("who").textContent = `${ME.person}さんの画面${role ? `（${role.split("（")[0]}）` : ""}`;
  $("review-meta").textContent = (role ? `このセッションでのあなたの役割: ${role} / ` : "") +
    `長さ ${fmtClock(tMax)} / 音声: ${audio ? `${audio.duration_s}s` : "なし"}` +
    (profile?.hr_median_bpm != null ? ` / あなたの普段の脈 ${profile.hr_median_bpm}bpm（±${profile.hr_spread_bpm}）` : "");
  $("audio").hidden = !audio;
  if (audio) $("audio").src = `/api/sessions/${encodeURIComponent(id)}/audio`;
  $("waiting").hidden = data.released;
  $("body-summary").hidden = !data.released || $("hide-ai").checked;
  if (data.released) renderBodySummary($("body-summary"), data.candidates?.body_summary?.[ME.person], "この記録で、あなたの身体のデータが結果に与えた影響");
  for (const el of ["transcript", "export-panel"]) $(el).hidden = !data.released;
  renderTranscript();
  drawReview();
  if (typeof renderConsult === "function") renderConsult(); // consult.js
  if (!data.released) waitForRelease(id); // server/release.py: results appear all at once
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
  const hide = $("hide-ai").checked;
  const dev = review.data.device || { gsr: { t: [], adc: [] }, ppg: { t: [], ir: [] } };
  const c = review.data.candidates;
  const events = hide || !c ? [] : [
    ...c.rows.flatMap((r) => r.reactions || []).map((r) => ({ t: r.t_ms, linked: true })),
    ...c.unlinked_reactions.map((r) => ({ t: r.t_ms, linked: false })),
  ];
  const bands = (signal) => (hide ? [] : (c?.periods || [])
    .filter((p) => p.signal === signal).map((p) => [p.start_ms, p.end_ms]));
  const gaps = c?.gaps?.[ME.person] || [];
  drawSeries($("rev-gsr"), dev.gsr.t, dev.gsr.adc, 0, review.tMax, myColor(), { marks, cursor, events, gaps, bands: bands("eda") });
  const pulse = pulseSeries(c, ME.person, dev);
  $("rev-ppg").dataset.label = `あなたの${pulse.label}`;
  drawSeries($("rev-ppg"), pulse.t, pulse.v, 0, review.tMax, myColor(),
    { marks, cursor, events, gaps, bands: bands("hr"), unit: pulse.unit, minValid: pulse.minValid });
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
const CATEGORY = {
  priority: ["振り返り優先", "lv3", "発言の段階が高く、あなたに反応あり"],
  audio_only: ["発言由来", "lv2", "発言の段階が高い。あなたの反応は検出されず（反応がない＝問題ない、ではない）"],
  ask: ["気になれば確認", "lv1", "あなたに反応あり。発言の段階は低い。原因は決めつけない"],
};
const ANSWERS = [["discomfort", "不快だった"], ["no_discomfort", "不快ではない"], ["unsure", "分からない"]];

function reactionText(r) {
  const parts = [r.gsr_z != null ? `GSR反応 z=${r.gsr_z}` : "脈が普段より高い（GSRの反応なし）"];
  if (r.gsr_recovery_s != null) parts.push(`回復 ${r.gsr_recovery_s}秒`);
  if (r.hr_delta_bpm != null) parts.push(`脈 ${r.hr_delta_bpm >= 0 ? "+" : ""}${r.hr_delta_bpm}bpm/1分`);
  if (r.hr_z != null) parts.push(`普段の脈との差 z=${r.hr_z}`);
  if (r.hr_recovery_s != null) parts.push(`脈の回復 ${r.hr_recovery_s}秒`);
  if (r.quality.includes("ppg_poor")) parts.push("脈は測定不良");
  if (r.quality.includes("gsr_settling")) parts.push("センサーを付け直した直後（値が落ち着く前）");
  return parts.join(" / ");
}

function selfReportControl(key) {
  const box = document.createElement("span");
  box.className = "self-report";
  const entry = review.data.self_report?.[key];
  const current = entry?.answer;
  const label = document.createElement("span");
  label.textContent = "あなたの評価:";
  box.append(label);
  for (const [value, text] of ANSWERS) {
    const b = document.createElement("button");
    b.className = `ghost small${current === value ? " chosen" : ""}`;
    b.textContent = text;
    b.addEventListener("click", (e) => {
      e.stopPropagation();
      saveSelfReport(key, current === value ? null : value, entry?.note);
    });
    box.append(b);
  }
  const note = document.createElement("input");
  note.placeholder = "メモ（任意・評価を選んでから）";
  note.maxLength = 500;
  note.value = entry?.note || "";
  note.disabled = !current;
  note.addEventListener("click", (e) => e.stopPropagation());
  note.addEventListener("change", () => saveSelfReport(key, current, note.value.trim() || null));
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

async function saveSelfReport(key, answer, note) {
  try {
    review.data.self_report = await meApi("PUT", sessionPath(`/self-report/${encodeURIComponent(key)}`),
      { answer, note: note || null });
    renderTranscript();
  } catch (err) {
    $("export-msg").textContent = `評価の保存に失敗: ${err.message}`;
  }
}

function segmentBadges(seg, row, j, transcript) {
  const badges = document.createElement("span");
  badges.className = "badges";
  const effect = bodyEffectBadge(row);
  if (effect) badges.append(effect);
  if (row?.category && CATEGORY[row.category]) {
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
        "AIの段階（発言の内容）に、あなたの身体の反応で+1した表示上の優先度。AIの段階そのものは変えていない"));
    } else {
      badges.append(badge(`L${j.level}`, `lv${j.level}`, "rubric v1 の段階（0〜3）"));
    }
    for (const t of j.types) badges.append(badge(TYPE_LABELS[t] || t));
  }
  return badges;
}

// My own utterance: only the AI's reading of the words. The row's priority/category come from the
// listener's body, so they are never shown here (the server does not send them either).
function ownBadges(seg, j, transcript) {
  const badges = document.createElement("span");
  badges.className = "badges";
  if (seg.loud_db != null && seg.loud_db >= transcript.loud_threshold_db) {
    badges.append(badge(`大声 +${seg.loud_db}dB`, "loud", "あなたの普段の声との差"));
  }
  if (seg.overlap) badges.append(badge("重なり", "", "相手の発言と重なっている"));
  if (j) {
    badges.append(badge(`自分の発言 L${j.level}`, `own lv${j.level}`,
      "あなたの発言をAIが rubric v1 に照らした目安（0〜3）。言い方を見直す参考で、ハラスメントの認定ではない"));
    for (const t of j.types) badges.append(badge(TYPE_LABELS[t] || t, "own"));
  }
  return badges;
}

function ownDetails(j) {
  if (!j || j.level === 0 || !j.reason) return [];
  const span = document.createElement("span");
  span.className = "reason own";
  span.textContent = `AI（あなたの発言の見直しの参考）: ${j.reason}`;
  return [span];
}

function segmentDetails(row, j) {
  const details = [];
  if (j && j.level > 0 && j.reason) details.push(`AI: ${j.reason}`);
  for (const r of row?.reactions || []) details.push(`あなたの身体: ${reactionText(r)}`);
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
    const who = document.createElement("span");
    who.className = "who";
    who.textContent = seg.speaker === ME.person ? "あなた" : seg.speaker ? "相手" : "話者?";
    const text = document.createElement("span");
    text.className = "text";
    text.textContent = seg.text;
    const heard = seg.speaker === otherPerson();
    const mine = seg.speaker === ME.person;
    const row = heard ? fused.get(seg.id) : null;
    const j = judged.get(seg.id);
    let badges = document.createElement("span");
    if (!hideAi && heard) badges = segmentBadges(seg, row, j, transcript);
    if (!hideAi && mine) badges = ownBadges(seg, j, transcript);
    li.append(time, who, text, badges);
    if (!hideAi && heard) li.append(...segmentDetails(row, j));
    if (!hideAi && mine) li.append(...ownDetails(j));
    li.classList.toggle("own-flag", !hideAi && mine && (j?.level ?? 0) >= (review.data.analysis?.candidate_level ?? 2));
    if (heard) li.append(selfReportControl(`seg:${seg.id}`));
    li.classList.toggle("candidate", !hideAi && ["priority", "audio_only"].includes(row?.category));
    const effect = hideAi ? null : bodyEffect(row);
    li.classList.toggle("body-changed", !!effect && ["raised", "only"].includes(effect.kind));
    li.classList.toggle("body-unmeasured", effect?.kind === "unmeasured");
    li.addEventListener("click", () => seek(seg.start_ms));
    ol.append(li);
  }
  if (!ol.children.length) {
    const li = document.createElement("li");
    li.textContent = "まだ文字起こしがありません（運営画面で解析します）。";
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
    text.textContent = reactionText(r);
    li.append(time, text, selfReportControl(`rx:${ME.person}:${r.t_ms}`));
    li.addEventListener("click", () => seek(r.t_ms - 3000));
    ul.append(li);
  }
}

$("export-btn").addEventListener("click", async () => {
  if (!review) return;
  const scenes = [...exportSelection];
  if (!scenes.length) {
    $("export-msg").textContent = "書き出す場面を選んでください";
    return;
  }
  try {
    const res = await meFetch(sessionPath("/export"), {
      scenes, include_audio: $("export-audio").checked, include_ai: $("export-ai").checked,
    });
    const blob = await res.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${review.id}-${ME.person}-record.html`;
    a.click();
    URL.revokeObjectURL(a.href);
    $("export-msg").textContent = `書き出しました（${scenes.length}場面）。開いて内容を確認してから使ってください。`;
  } catch (err) {
    $("export-msg").textContent = `書き出せません: ${err.message}`;
  }
});

$("session-list").addEventListener("change", (e) => openReview(e.target.value).catch((err) => {
  $("review-meta").textContent = `読み込み失敗: ${err.message}`;
}));
$("refresh").addEventListener("click", () => loadSessionList($("session-list").value));
$("audio").addEventListener("timeupdate", drawReview);
$("hide-ai").addEventListener("change", () => {
  if (!review) return;
  $("body-summary").hidden = !review.data.released || $("hide-ai").checked;
  renderTranscript();
  drawReview();
});
document.querySelectorAll("#review-charts canvas").forEach((c) =>
  c.addEventListener("click", (e) => review && seek((e.offsetX / c.clientWidth) * review.tMax)));
window.addEventListener("resize", drawReview);
setInterval(renderLive, 1000 / LIVE_FPS);

// ---------- start -------------------------------------------------------------
(() => {
  const wanted = new URLSearchParams(location.search).get("person");
  const person = DEVICES.includes(wanted) ? wanted : "A";
  $("person").value = person;
  $("person").addEventListener("change", () => { $("token").value = storedToken($("person").value); });
  api("GET", "/api/config").then((config) => {
    if (config.demo) {
      // demo: no token. Still only this person's data is shown and returned by the server.
      const other = person === "A" ? "B" : "A";
      $("switch-person").href = `me.html?person=${other}`;
      $("switch-person").textContent = `${other}さんの画面へ`;
      $("switch-person").hidden = false;
      enter(person, "");
      return;
    }
    const saved = storedToken(person);
    if (saved) enter(person, saved);
  }).catch(() => {});
})();
