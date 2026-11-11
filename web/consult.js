"use strict";
// After the meeting: the person's own feedback, and an optional report they send to the desk.
// Runs on the person's own screen (me.js: ME, meApi, meFetch, sessionPath, review, exportSelection).
// Nothing is sent without preview + confirmation.

const OVERALL_LABELS = {
  fine: "特に気になることはなかった",
  bothered: "少し気になることがあった",
  want_consult: "誰かに相談したい",
  skip: "答えない",
};
let deskAvailable = false;
let previewedBody = null; // the exact request that was previewed; sending anything else needs a new preview

function setDeskAvailable(value) {
  deskAvailable = !!value;
  if (review) renderConsult();
}

function deskBody() {
  return {
    scenes: [...exportSelection],
    include_audio: $("desk-audio").checked,
    include_ai: $("desk-ai").checked,
    message: $("desk-message").value.trim() || null,
  };
}

function resetPreview() {
  previewedBody = null;
  $("desk-frame").hidden = true;
  $("desk-frame").removeAttribute("srcdoc");
  $("desk-confirm").checked = false;
  $("desk-confirm-wrap").hidden = true;
  $("desk-send").disabled = true;
}

function renderFeedback() {
  const mine = review?.data.feedback || {};
  document.querySelectorAll('input[name="fb-overall"]').forEach((r) => { r.checked = r.value === mine.overall; });
  $("fb-note").value = mine.note || "";
  $("fb-msg").textContent = mine.overall ? `保存済み: ${OVERALL_LABELS[mine.overall]}` : "";
}

function renderSent() {
  const sent = review?.data.consult_sent || [];
  $("desk-sent").replaceChildren(
    ...sent.map((s) => {
      const li = document.createElement("li");
      li.textContent = `${new Date(s.sent_unix_ms).toLocaleString()} に送信（受付番号 ${s.receipt}、場面 ${s.ranges.length} 件）`;
      return li;
    }),
  );
}

function updateDeskCount() {
  $("desk-count").textContent = exportSelection.size;
}

function renderConsult() {
  if (!review) return;
  renderFeedback();
  renderSent();
  updateDeskCount();
  resetPreview();
  $("desk-msg").textContent = deskAvailable ? "" : "相談窓口が設定されていないため送信できません（README「相談窓口」）";
}

async function saveFeedback() {
  if (!review) return;
  const picked = document.querySelector('input[name="fb-overall"]:checked');
  try {
    review.data.feedback = await meApi("PUT", sessionPath("/feedback"), {
      overall: picked ? picked.value : null,
      note: $("fb-note").value.trim() || null,
    });
    $("fb-msg").textContent = picked ? `保存しました: ${OVERALL_LABELS[picked.value]}` : "回答を消しました";
    resetPreview();
  } catch (err) {
    $("fb-msg").textContent = `保存できません: ${err.message}`;
  }
}

async function previewDesk() {
  if (!review) return;
  const body = deskBody();
  try {
    const res = await meFetch(sessionPath("/consult/preview"), body);
    $("desk-frame").srcdoc = await res.text();
    $("desk-frame").hidden = false;
    $("desk-confirm-wrap").hidden = !deskAvailable;
    previewedBody = JSON.stringify(body);
    if (deskAvailable) $("desk-msg").textContent = "内容を確認してください。まだ送っていません。";
  } catch (err) {
    resetPreview();
    $("desk-msg").textContent = `確認できません: ${err.message}`;
  }
}

async function sendDesk() {
  if (!review || !previewedBody || !$("desk-confirm").checked) return;
  if (JSON.stringify(deskBody()) !== previewedBody) {
    resetPreview();
    $("desk-msg").textContent = "内容が変わりました。もう一度確認してください。";
    return;
  }
  $("desk-send").disabled = true;
  try {
    const sentBody = JSON.parse(previewedBody);
    const r = await meApi("POST", sessionPath("/consult/send"), { ...sentBody, confirmed: true });
    review.data.consult_sent = [
      ...(review.data.consult_sent || []),
      { receipt: r.receipt, sent_unix_ms: r.sent_unix_ms, ranges: sentBody.scenes },
    ];
    resetPreview();
    renderSent();
    $("desk-msg").textContent = `送信しました（受付番号 ${r.receipt}）。`;
  } catch (err) {
    $("desk-send").disabled = false;
    $("desk-msg").textContent = `送れませんでした: ${err.message}`;
  }
}

$("fb-save").addEventListener("click", saveFeedback);
$("desk-preview").addEventListener("click", previewDesk);
$("desk-send").addEventListener("click", sendDesk);
$("desk-confirm").addEventListener("change", (e) => { $("desk-send").disabled = !e.target.checked || !previewedBody; });
["desk-message", "desk-audio", "desk-ai"].forEach((id) => $(id).addEventListener("input", resetPreview));
// "相談用に含める" checkboxes live in me.js; any change there changes what would be sent
$("transcript").addEventListener("change", () => { updateDeskCount(); resetPreview(); });
$("unlinked").addEventListener("change", () => { updateDeskCount(); resetPreview(); });
