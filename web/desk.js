"use strict";
// Desk inbox viewer. The token stays in this tab only (sessionStorage).
const $ = (id) => document.getElementById(id);
const OVERALL = { fine: "特に気になることはなかった", bothered: "少し気になることがあった", want_consult: "誰かに相談したい" };

function token() {
  return $("token").value;
}

async function deskFetch(path) {
  const res = await fetch(path, { headers: { "X-Desk-Token": token() } });
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `HTTP ${res.status}`);
  return res;
}

async function openReport(id) {
  try {
    $("frame").srcdoc = await (await deskFetch(`/api/desk/reports/${encodeURIComponent(id)}`)).text();
    $("frame").hidden = false;
  } catch (err) {
    $("msg").textContent = `開けません: ${err.message}`;
  }
}

async function load() {
  $("msg").textContent = "";
  try {
    sessionStorage.setItem("deskToken", token());
  } catch { /* storage may be blocked; the token is just not remembered */ }
  try {
    const list = await (await deskFetch("/api/desk/reports")).json();
    $("reports").replaceChildren(
      ...list.map((m) => {
        const li = document.createElement("li");
        const b = document.createElement("button");
        b.className = "ghost";
        b.textContent = "開く";
        b.addEventListener("click", () => openReport(m.report_id));
        const text = document.createElement("span");
        text.textContent = ` ${new Date(m.received_unix_ms).toLocaleString()} / ${m.by}さん / 場面 ${m.scenes} 件` +
          (OVERALL[m.overall] ? ` / ${OVERALL[m.overall]}` : "");
        li.append(b, text);
        return li;
      }),
    );
    if (!list.length) $("msg").textContent = "まだ届いていません";
  } catch (err) {
    $("msg").textContent = `読み込めません: ${err.message}`;
  }
}

try {
  $("token").value = sessionStorage.getItem("deskToken") || "";
} catch { /* ignore */ }
$("load").addEventListener("click", load);
fetch("/api/config").then((r) => r.json()).then((c) => {
  if (c.demo) { $("token").disabled = true; $("token").placeholder = "デモ: 不要"; load(); }
}).catch(() => {});
