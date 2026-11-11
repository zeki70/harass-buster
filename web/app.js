"use strict";
// Operator screen: session control, link status, running the analysis, fixing speakers.
// It never receives body data, AI results or anyone's answers (server/main.py timeline + /ws/ui).

const JOB_POLL_MS = 2000;
const REST_MAX_MS = 5 * 60 * 1000; // server/analysis/pipeline.py REST_MAX_MS
const JOB_NAMES = { transcribe: "文字起こし", classify: "AI判定", analyze: "まとめて解析" };
const STATE_NAMES = { running: "実行中…", done: "完了", error: "失敗" };

// ---------- session control ----------------------------------------------
function renderSession(s) {
  $("session-idle").hidden = !!s;
  $("session-active").hidden = !s;
  if (!s) return;
  $("active-id").textContent = s.session_id;
  $("elapsed").textContent = fmtClock(s.elapsed_ms);
  $("rec-badge").hidden = !s.recording_audio;
  const btn = $("baseline-end");
  if (s.elapsed_ms > REST_MAX_MS && !btn.disabled) {
    // pressed this late it would make the whole talk "usual" (2026-11-05); the server ignores it too
    btn.disabled = true;
    btn.textContent = "安静区間なし（会話全体を基準にします）";
  }
}

let demoMode = false;

$("consent").addEventListener("change", (e) => { $("start").disabled = !e.target.checked; });

async function loadDemoSources() {
  const list = await api("GET", "/api/sessions");
  const sources = list.filter((m) => m.audio && m.stop_unix_ms && !m.demo_source);
  $("demo-source").replaceChildren(...sources.map((m) => new Option(m.session_id, m.session_id)));
  const preferred = sources.find((m) => m.session_id.endsWith("-phys")); // synthetic A/B body data included
  if (preferred) $("demo-source").value = preferred.session_id;
  $("demo-create").disabled = !sources.length;
}

$("demo-create").addEventListener("click", async () => {
  $("demo-msg").textContent = "";
  try {
    const r = await api("POST", "/api/demo/sessions", { source: $("demo-source").value });
    await loadSessionList(r.session_id);
    await openSession(r.session_id);
    $("demo-msg").textContent = `${r.session_id} を作りました。「まとめて解析」を押してください。`;
  } catch (err) {
    $("demo-msg").textContent = `作れません: ${err.message}`;
  }
});

function applyDemo(config) {
  demoMode = !!config.demo;
  $("demo-banner").hidden = !demoMode;
  if (demoMode) loadDemoSources().catch(() => {});
  if (demoMode && current && typeof renderOverview === "function") renderOverview(); // config may arrive late
  if (demoMode) {
    $("consent").checked = true; // demo with mock data: agreed once for the whole demo
    $("start").disabled = false;
  }
}

function audioSource() {
  return document.querySelector('input[name="audio-source"]:checked').value;
}

function renderVideoOpts() {
  const video = audioSource() === "pc";
  $("video-opts").hidden = !video;
  const other = $("wearer").value === "A" ? "B" : "A";
  $("other-id").textContent = other;
  $("other-id2").textContent = other;
}

document.querySelectorAll('input[name="audio-source"]').forEach((r) => r.addEventListener("change", renderVideoOpts));
$("wearer").addEventListener("change", renderVideoOpts);

$("start").addEventListener("click", async () => {
  $("session-msg").textContent = "";
  const video = audioSource() === "pc";
  try {
    await api("POST", "/api/sessions", {
      session_id: $("sid").value.trim() || null,
      record_audio: $("rec-audio").checked,
      consent_confirmed: $("consent").checked,
      audio_source: audioSource(),
      wearer: video ? $("wearer").value : null,
    });
    if (!demoMode) {
      $("consent").checked = false; // consent is per session outside the demo
      $("start").disabled = true;
    }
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
    await openSession(manifest.session_id);
  } catch (err) {
    $("session-msg").textContent = `停止できません: ${err.message}`;
  }
});

// ---------- analysis --------------------------------------------------------
let current = null; // { id, data }

async function loadSessionList(select) {
  const list = await api("GET", "/api/sessions");
  const sel = $("session-list");
  sel.replaceChildren(new Option("セッションを選択", ""));
  for (const m of list) {
    sel.add(new Option(`${m.session_id}${m.stop_unix_ms ? "" : "（記録中/異常終了）"}`, m.session_id));
  }
  if (select) sel.value = select;
}

async function openSession(id) {
  if (!id) { $("review").hidden = true; current = null; return; }
  const data = await api("GET", `/api/sessions/${encodeURIComponent(id)}/timeline`);
  current = { id, data };
  $("review").hidden = false;
  const m = data.manifest;
  const audio = m.audio;
  const len = (m.stop_unix_ms || Date.now()) - m.start_unix_ms;
  const roles = m.roles ? ` / 役割: ${Object.entries(m.roles).map(([k, v]) => `${k}=${v.split("（")[0]}`).join("、")}` : "";
  $("review-meta").textContent = `長さ ${fmtClock(len)} / 音声: ${audio ? `${audio.duration_s}s（${audio.input_device || "?"}）` : "なし"}` +
    (audio && audio.error ? ` / 録音エラー: ${audio.error}` : "") + roles;
  $("audio").hidden = !audio;
  if (audio) $("audio").src = `/api/sessions/${encodeURIComponent(id)}/audio`;
  for (const b of ["analyze", "transcribe"]) $(b).disabled = !audio;
  $("use-ai").checked = false; // opt-in per session, never carried over
  renderRelease();
  renderTranscript();
  renderJobs(data.jobs);
  if (typeof renderOverview === "function") renderOverview(); // overview.js (demo only)
  if (Object.values(data.jobs || {}).some((j) => j?.state === "running")) pollJobs(id); // started elsewhere
}

function renderRelease() {
  const released = current.data.released;
  $("release-state").textContent = released
    ? "結果は公開済み（各自の画面に表示されています）"
    : "まだ公開前: 「まとめて解析」が終わるまで、文字起こしと結果はどの画面にも表示されません";
  $("swap").disabled = !released;
}

function renderTranscript() {
  const ol = $("transcript");
  ol.replaceChildren();
  for (const seg of current.data.transcript?.segments || []) {
    const li = document.createElement("li");
    const time = document.createElement("time");
    time.textContent = fmtClock(seg.start_ms);
    const sel = document.createElement("select");
    for (const [v, label] of [["", "話者?"], ["A", "A"], ["B", "B"]]) sel.add(new Option(label, v));
    sel.value = seg.speaker || "";
    sel.title = { auto: "声から自動推定", auto_video: "動画の声として自動で割り当て", ai: "AIが内容から推定" }[seg.speaker_source] || "手動設定";
    sel.addEventListener("change", () => setSpeaker(seg.id, sel.value || null));
    const text = document.createElement("span");
    text.className = "text";
    text.textContent = seg.text;
    li.append(time, sel, text);
    ol.append(li);
  }
  if (!ol.children.length) {
    const li = document.createElement("li");
    li.textContent = current.data.released ? "発言はありませんでした。" : "「まとめて解析」が終わると表示されます。";
    ol.append(li);
  }
}

async function setSpeaker(segId, speaker) {
  try {
    current.data.transcript = await api(
      "PUT", `/api/sessions/${encodeURIComponent(current.id)}/transcript/${segId}`, { speaker });
  } catch (err) {
    $("job").textContent = `話者の保存に失敗: ${err.message}`;
  }
}

function renderJobs(jobs) {
  const parts = [];
  for (const [kind, job] of Object.entries(jobs || {})) {
    if (!job) continue;
    let s = `${JOB_NAMES[kind]}: ${STATE_NAMES[job.state] || job.state}`;
    if (job.state === "running") {
      const pct = job.fraction != null ? ` ${Math.round(job.fraction * 100)}%` : "";
      const elapsed = job.started_unix_ms ? `（経過 ${fmtClock(Date.now() - job.started_unix_ms)}）` : "";
      s = `${JOB_NAMES[kind]}: ${job.stage || "実行中"}${pct}…${elapsed}`;
    }
    if (job.error) s += ` (${job.error})`;
    if (kind === "transcribe" && job.diarization && !job.diarization.engine) s += "（話者分離なし）";
    if (kind === "classify" && job.state === "done") s += `（候補 ${job.candidates}件）`;
    if (kind === "analyze" && job.state === "done") {
      s += `（${job.segments}発言${job.diarization && !job.diarization.engine ? "、話者分離なし" : ""}` +
        `${job.ai ? "、AI判定あり" : "、AI判定なし"}）`;
    }
    parts.push(s);
  }
  $("job").textContent = parts.join(" / ");
}

async function runJob(kind, body) {
  const id = current.id;
  try {
    await api("POST", `/api/sessions/${encodeURIComponent(id)}/${kind}`, body);
  } catch (err) {
    $("job").textContent = `${JOB_NAMES[kind]}を開始できません: ${err.message}`;
    return;
  }
  pollJobs(id);
}

let jobPoll = null;

function pollJobs(id) {
  clearInterval(jobPoll);
  jobPoll = setInterval(async () => {
    const data = await api("GET", `/api/sessions/${encodeURIComponent(id)}/timeline`).catch(() => null);
    if (!data || current?.id !== id) { clearInterval(jobPoll); return; }
    renderJobs(data.jobs);
    if (!Object.values(data.jobs).some((j) => j?.state === "running")) {
      clearInterval(jobPoll);
      current.data = data;
      renderRelease();
      renderTranscript();
      if (typeof renderOverview === "function") renderOverview();
    }
  }, JOB_POLL_MS);
}

$("analyze").addEventListener("click", () => runJob("analyze", { use_ai: $("use-ai").checked }));
$("transcribe").addEventListener("click", () => runJob("transcribe"));
$("classify").addEventListener("click", () => runJob("classify"));
$("swap").addEventListener("click", async () => {
  try {
    current.data.transcript = await api("POST", `/api/sessions/${encodeURIComponent(current.id)}/transcript/swap-speakers`);
    renderTranscript();
  } catch (err) {
    $("job").textContent = `入れ替えに失敗: ${err.message}`;
  }
});
$("session-list").addEventListener("change", (e) => openSession(e.target.value).catch((err) => {
  $("review-meta").textContent = `読み込み失敗: ${err.message}`;
}));
$("refresh").addEventListener("click", () => loadSessionList($("session-list").value));

// ---------- websocket -----------------------------------------------------
function connect() {
  const ws = new WebSocket(wsUrl("/ws/ui"));
  ws.onopen = () => { $("conn").textContent = "server: 接続中"; $("conn").className = "pill on"; };
  ws.onclose = () => {
    $("conn").textContent = "server: 切断（再接続中）";
    $("conn").className = "pill off";
    setTimeout(connect, 1500);
  };
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.kind !== "status") return;
    Object.values(msg.devices).forEach((d) => renderDeviceCard($(`dev-${d.device_id}`), d, `端末 ${d.device_id}`));
    renderSession(msg.session);
  };
}

DEVICES.forEach((d) => renderDeviceCard($(`dev-${d}`), { rates_hz: {} }, `端末 ${d}`));
api("GET", "/api/config").then(applyDemo).catch(() => {});
loadSessionList().catch(() => {});
connect();
