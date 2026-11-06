// 넷닥 화면. 외부 라이브러리 없음 (오프라인 동작).
"use strict";

const LABEL = {
  C01: "와이파이 장치", C02: "와이파이 연결", C03: "IP 주소", C04: "공유기 응답", C05: "인터넷 연결",
  C06: "주소 찾기 (DNS)", C07: "웹 사이트 열기", C08: "웹을 막는 PC 설정", C09: "최근 끊김", C10: "절전 설정",
};
// 위에서 아래로 그린다: 인터넷 → 공유기 → 노트북 (아래 계층이 아래쪽)
const PATH = [
  { zone: "인터넷" }, "C07", "C06", "C05",
  { zone: "공유기" }, "C04",
  { zone: "내 노트북" }, "C03", "C02", "C01",
];
const SIDE = ["C08", "C09", "C10"];
const ST_KO = { normal: "정상", warning: "주의", problem: "문제", error: "확인 불가", running: "검사 중", pending: "" };
const AI_KO = {
  unknown: "AI 확인 중", off: "AI 꺼짐, 규칙 판정만", no_model: "netdoc 모델 없음", cold: "AI 대기",
  warming: "AI 준비 중", ready: "AI 준비됨", error: "AI 오류",
};
const PHASE_KO = { backup: "백업 중", apply: "적용 중", verify: "확인 검사 중", restore: "되돌리는 중" };

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let catalog = {};
let status = null;
let es = null;
let timerId = null;
let aiBarId = null;
let findings = {};
let session = { runId: null, canApply: false, final: null };

async function api(path, opts = {}) {
  const r = await fetch(path, {
    ...opts,
    headers: { "Content-Type": "application/json", "X-NetDoc": "1", ...(opts.headers || {}) },
  });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = body.detail;
    const err = new Error(typeof d === "string" ? d : d?.message || `요청 실패 (${r.status})`);
    err.status = r.status; err.body = d;
    throw err;
  }
  return body;
}

// ---------------------------------------------------------------- 연결 경로
function nodeHTML(id) {
  return `<span class="dot" aria-hidden="true"></span>
    <div class="head"><span class="code">${id}</span><span class="label">${LABEL[id]}</span>
    <span class="tag" hidden></span><span class="state"></span></div>
    <div class="val"></div>`;
}

function buildPath() {
  $("#ladder").innerHTML = PATH.map((p) =>
    typeof p === "string"
      ? `<li class="node" id="n-${p}" data-status="pending">${nodeHTML(p)}</li>`
      : `<li class="zone">${p.zone}</li>`).join("");
  $("#side").innerHTML = SIDE.map((id) => `<li class="node" id="n-${id}" data-status="pending">${nodeHTML(id)}</li>`).join("");
}

function setNode(id, st, value) {
  const n = $(`#n-${id}`);
  if (!n) return;
  n.dataset.status = st;
  n.querySelector(".state").textContent = ST_KO[st] ?? "";
  n.querySelector(".val").textContent = value ?? "";
  n.querySelector(".val").title = value ?? "";
}

function allNodes(st) {
  [...PATH.filter((p) => typeof p === "string"), ...SIDE].forEach((id) => setNode(id, st, ""));
}

function markRoot(root, consequences) {
  document.querySelectorAll(".node").forEach((n) => {
    n.classList.remove("root", "after");
    const t = n.querySelector(".tag"); t.hidden = true; t.textContent = "";
  });
  if (root) {
    const n = $(`#n-${root}`);
    if (n) { n.classList.add("root"); const t = n.querySelector(".tag"); t.textContent = "원인"; t.hidden = false; }
  }
  (consequences || []).forEach((id) => {
    const n = $(`#n-${id}`);
    if (n) { n.classList.add("after"); const t = n.querySelector(".tag"); t.textContent = "영향"; t.hidden = false; }
  });
}

function renderRow(f) {
  findings[f.id] = f;
  $("#rows").innerHTML = Object.keys(findings).sort().map((id) => {
    const x = findings[id];
    return `<tr><td>${id} ${esc(LABEL[id])}</td><td class="st ${x.status}">${ST_KO[x.status]}</td>
      <td>${esc(x.summary)}<div class="ev">${esc(x.evidence)}</div></td></tr>`;
  }).join("");
}

// ---------------------------------------------------------------- 결과 카드
function rxMeta(r) {
  const meta = [r.cause];
  if (r.kind === "guide") meta.push("안내만, 설정 변경 없음");
  else if (r.kind === "report") meta.push("신고서만 작성, 설정 변경 없음");
  else meta.push(r.admin ? "관리자 권한" : "일반 권한");
  if (r.backup) meta.push(`백업: ${r.backup}`);
  return meta;
}

function rxItem(id, chosen, checked = true) {
  const r = catalog[id];
  if (!r) return `<li><span class="rxid">${esc(id)}</span><div><b>알 수 없는 처방</b></div></li>`;
  const box = session.canApply
    ? `<input type="checkbox" class="rx-check" value="${r.id}"${checked ? " checked" : ""} aria-label="${esc(r.name)} 적용">` : "";
  return `<li data-rx="${r.id}"><label class="rx-row">${box}<span class="rxid">${r.id}</span>
    <div><b>${esc(r.name)}</b>${chosen ? `<span class="who">${chosen === "ai" ? "AI가 고름" : "규칙이 고름"}</span>` : ""}
    <div class="rx-meta">${rxMeta(r).map((m) => `<span>${esc(m)}</span>`).join("")}</div>
    <p class="rx-msg" hidden></p></div></label></li>`;
}

function renderVerdict(d, label) {
  $("#intro").hidden = true;
  const res = $("#result");
  res.hidden = false;
  res.dataset.status = d.status;
  $("#vstatus").textContent = label || (d.status === "정상" ? "정상" : d.status === "주의" ? "주의가 필요해요" : "문제를 찾았어요");
  $("#title").textContent = d.title;
  $("#cause").textContent = d.cause;
  const parts = [];
  if (d.root_cause_check) parts.push(`원인 위치 <b>${d.root_cause_check}</b> ${esc(LABEL[d.root_cause_check])}`);
  if (d.consequences?.length) parts.push(`그 영향으로 실패 <b>${d.consequences.join(", ")}</b>`);
  $("#where").innerHTML = parts.join("<br>");
  markRoot(d.root_cause_check, d.consequences);
}

function renderRx(d) {
  const list = d.prescriptions || [];
  const source = d.prescriptions_source || "rule";
  const ruleList = d.rule?.prescriptions;
  // AI가 고른 처방은 체크해 두고, 규칙만 제안한 처방은 체크 없이 함께 보여 준다 (사용자가 고를 수 있게)
  // 규칙 처방을 쓰는 경우엔 AI가 고른 다른 처방을, AI 처방을 쓰는 경우엔 규칙 처방을 체크 없이 함께 보여 준다
  const others = source === "ai" ? (ruleList || []) : (d.ai_prescriptions || []);
  const extra = others.filter((id) => !list.includes(id));
  const extraWho = source === "ai" ? "rule" : "ai";
  $("#rx-list").innerHTML = list.map((id) => rxItem(id, source === "ai" ? "ai" : "rule")).join("")
    + extra.map((id) => rxItem(id, extraWho, false)).join("");
  const empty = $("#rx-empty");
  empty.hidden = list.length + extra.length > 0;
  empty.textContent = d.fixable === false ? "내 PC 설정으로는 고칠 수 없는 문제예요." : "적용할 처방이 없어요.";
  let src = source === "ai" ? "AI가 카탈로그에서 고른 처방" : "규칙 판정이 고른 처방";
  if (source === "ai" && ruleList && ruleList.join() !== list.join()) {
    src += `, 규칙 판정은 ${ruleList.length ? ruleList.join(", ") : "처방 없음"}`;
  }
  $("#rx-source").textContent = list.length ? `${src}, 영향이 작은 것부터` : "";
  $("#rx-actions").hidden = !(list.length + extra.length);
  $("#confirm").hidden = true;
  updateApply();
}

function selectedRx() {
  return [...document.querySelectorAll(".rx-check:checked")].map((c) => c.value);
}

function updateApply() {
  const btn = $("#apply");
  const n = selectedRx().length;
  btn.disabled = !session.canApply || n === 0;
  $("#apply-hint").textContent = session.canApply
    ? "고른 처방만 적용합니다. 바꾸기 전 설정을 백업하고, 효과가 없으면 원래대로 되돌립니다."
    : "지난 기록은 볼 수만 있어요. 처방을 적용하려면 다시 진단하세요.";
}

// ---------------------------------------------------------------- AI 소견
function aiWait(estimate) {
  clearInterval(aiBarId);
  $("#ai").hidden = false;
  $("#ai-body").innerHTML = `<div class="ai-wait"><p>AI가 검사 결과를 엮어 원인을 추론하고 있어요. 약 ${estimate}초 걸립니다.</p>
    <div class="bar"><i id="ai-bar"></i></div></div>`;
  const t0 = Date.now();
  aiBarId = setInterval(() => {
    const p = Math.min(95, ((Date.now() - t0) / 1000 / estimate) * 100);
    const bar = $("#ai-bar");
    if (bar) bar.style.width = `${p}%`;
  }, 500);
}

function aiDone(final) {
  clearInterval(aiBarId);
  const a = final.ai;
  if (!a) return;
  $("#ai").hidden = false;
  const rule = final.rule || {};
  const agree = a.root_cause_check === rule.root_cause_check
    ? `<p class="agree same">규칙 판정과 같은 원인${a.root_cause_check ? ` (${a.root_cause_check})` : ""}을 지목했어요</p>`
    : `<p class="agree diff">AI는 ${a.root_cause_check || "원인 없음"}, 규칙 판정은 ${rule.root_cause_check || "원인 없음"}을 원인으로 봤어요. 큰 진단명은 규칙 판정을 따릅니다.</p>`;
  const warn = a.warnings?.length
    ? `<h4 class="ai-warn-title">확인이 필요한 부분</h4><ul class="ai-warn">${a.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : "";
  const s = a.stats || {};
  const meta = [`답변 ${(a.duration_ms / 1000).toFixed(0)}초`];
  if (s.output_tokens) meta.push(`출력 ${s.output_tokens}토큰`);
  if (s.tokens_per_sec) meta.push(`초당 ${s.tokens_per_sec}토큰`);
  if (a.attempts > 1) meta.push(`${a.attempts}번째 시도에서 성공`);
  $("#ai-body").innerHTML = `<p class="ai-cause">${esc(a.cause)}</p><p class="ai-explain">${esc(a.explain)}</p>
    ${agree}${warn}<p class="ai-meta">${esc(meta.join(", "))}</p>`;
}

function aiMessage(text) {
  clearInterval(aiBarId);
  $("#ai").hidden = false;
  $("#ai-body").innerHTML = `<p class="ai-fail">${esc(text)}</p>`;
}

// ---------------------------------------------------------------- 처방 적용
function askConfirm() {
  const ids = selectedRx();
  if (!ids.length) return;
  $("#confirm-list").innerHTML = ids.map((id) => {
    const r = catalog[id];
    const what = r.kind === "guide" ? "설정은 바꾸지 않고 해결 방법만 안내"
      : r.kind === "report" ? "설정은 바꾸지 않고 신고서만 작성"
      : `${r.backup ? `${r.backup}을(를) 백업한 뒤 ` : ""}${r.name}${r.admin ? " (관리자 권한)" : ""}`;
    return `<li><b>${r.id}</b> ${esc(what)}</li>`;
  }).join("");
  $("#rx-actions").hidden = true;
  $("#confirm").hidden = false;
  $("#confirm-yes").focus();
}

async function startApply() {
  const ids = selectedRx();
  $("#confirm").hidden = true;
  session.canApply = false;
  document.querySelectorAll(".rx-check").forEach((c) => { c.disabled = true; });
  busy(true, "처방 적용 중");
  try {
    const { job_id } = await api(`/api/runs/${encodeURIComponent(session.runId)}/apply`, {
      method: "POST", body: JSON.stringify({ rx: ids }),
    });
    follow(job_id);
  } catch (e) {
    busy(false);
    showError(e.message);
    $("#rx-actions").hidden = false;
  }
}

function setStep(s) {
  const li = $(`#rx-list li[data-rx="${s.rx}"]`);
  if (!li) return;
  li.dataset.step = s.phase === "done" ? s.status : "working";
  let chip = li.querySelector(".step");
  if (!chip) {
    chip = document.createElement("span");
    chip.className = "step";
    li.querySelector(".rx-row").appendChild(chip);
  }
  chip.textContent = s.phase === "done" ? s.status_ko : (PHASE_KO[s.phase] || "대기");
  const msg = li.querySelector(".rx-msg");
  msg.hidden = !s.message;
  msg.textContent = s.message || "";
  if (s.phase === "done" && s.text) showDoc(s);
}

function showDoc(s) {
  $("#doc").hidden = false;
  $("#doc-title").textContent = s.status === "report" ? "학교·통신사 신고서" : "방화벽 확인 안내";
  $("#doc-text").textContent = s.text;
  $("#doc-path").textContent = s.path ? `저장 위치: ${s.path}` : "";
}

function renderCompare(c) {
  const after = c.compare.after;
  if (!c.compare.rechecked) {
    $("#after").hidden = true;
    stopTimer("설정을 바꾸지 않아 다시 진단하지 않았어요");
    return;
  }
  $("#after").hidden = false;
  const fixed = c.steps.filter((s) => s.status === "fixed").map((s) => `${s.rx} ${s.name}`);
  $("#after-summary").textContent = (c.compare.resolved ? "해결됐어요. " : "아직 남은 문제가 있어요. ")
    + (fixed.length ? `효과가 있었던 처방: ${fixed.join(", ")}. ` : "")
    + `나아진 검사 ${c.compare.better}개, 나빠진 검사 ${c.compare.worse}개.`;
  $("#compare-rows").innerHTML = c.compare.rows.map((r) => `<tr data-change="${r.change}">
      <td>${r.id} ${esc(LABEL[r.id])}</td>
      <td><span class="st ${r.before}">${ST_KO[r.before]}</span><div class="ev">${esc(r.before_summary)}</div></td>
      <td><span class="st ${r.after}">${ST_KO[r.after]}</span><div class="ev">${esc(r.after_summary)}</div></td></tr>`).join("");
  renderVerdict(after.diagnosis, after.status === "정상" ? "처방 후 다시 진단한 결과" : "처방 후에도 남은 문제");
  session.runId = c.after_run_id;
}

// ---------------------------------------------------------------- 진단 흐름
function startTimer(label) {
  const t0 = Date.now();
  clearInterval(timerId);
  timerId = setInterval(() => { $("#timer").textContent = `${label} ${Math.floor((Date.now() - t0) / 1000)}초`; }, 250);
}

function stopTimer(text) {
  clearInterval(timerId);
  $("#timer").textContent = text;
}

function busy(on, label = "진단 중") {
  const b = $("#go");
  b.disabled = on;
  b.textContent = on ? label : "다시 진단";
}

function resetView() {
  findings = {};
  $("#rows").innerHTML = "";
  $("#error").hidden = true;
  $("#result").hidden = true;
  $("#after").hidden = true;
  $("#doc").hidden = true;
  $("#llm-raw").textContent = "아직 없음";
  session = { runId: null, canApply: false, final: null };
  markRoot(null, []);
  allNodes("running");
}

function showError(msg) {
  const e = $("#error");
  e.textContent = msg;
  e.hidden = false;
}

async function diagnose() {
  const mode = $("#mode").value;
  const body = mode === "live" ? { mode: "live" } : { mode: "sim", sim: mode };
  body.use_llm = $("#use-llm").checked;
  busy(true);
  try {
    const { job_id } = await api("/api/diagnose", { method: "POST", body: JSON.stringify(body) });
    follow(job_id);
  } catch (e) {
    if (e.status === 409 && e.body?.job_id) return follow(e.body.job_id);
    busy(false);
    showError(e.message);
  }
}

function follow(jobId) {
  if (es) es.close();
  es = new EventSource(`/api/jobs/${jobId}/events`);
  const on = (type, fn) => es.addEventListener(type, (ev) => { const m = JSON.parse(ev.data); fn(m.data, m); });

  // 진단
  on("start", () => { resetView(); startTimer("진단 중"); });
  on("check", (f) => { setNode(f.id, f.status, f.summary); renderRow(f); });
  on("checks_done", (d) => { $("#llm-input").textContent = d.llm_input || "(없음)"; });
  on("rule", (r) => {
    session.final = { ...r, prescriptions_source: "rule" };
    renderVerdict(session.final); renderRx(session.final);
    aiMessage("AI 진단을 준비하고 있어요.");
  });
  on("ai_start", (d) => aiWait(d.estimate_sec));
  on("ai", (d) => { $("#llm-raw").textContent = JSON.stringify(d.result, null, 1); });
  on("ai_fail", (d) => aiMessage(`AI 답을 받지 못해 규칙 판정 결과로 보여 드려요. ${d.error || ""}`));
  on("ai_skip", (d) => aiMessage(d.reason));

  // 처방
  on("apply_start", (d) => {
    startTimer("처방 적용 중");
    $("#rx-actions").hidden = true;
    d.steps.forEach(setStep);
  });
  on("rx", setStep);
  on("recheck_start", () => {
    startTimer("다시 진단 중");
    findings = {};
    $("#rows").innerHTML = "";
    allNodes("running");
    markRoot(null, []);
  });

  on("done", (d, ev) => {
    if (d.kind === "apply") {
      stopTimer(`처방과 재진단 끝, ${(ev.t_ms / 1000).toFixed(0)}초 걸림`);
      renderCompare(d);
    } else {
      session = { runId: d.run_id, canApply: (d.prescriptions || []).length + (d.rule?.prescriptions || []).length
        + (d.ai_prescriptions || []).length > 0, final: d };
      renderVerdict(d);
      renderRx(d);
      if (d.ai) aiDone(d);
      stopTimer(`진단 끝, ${(ev.t_ms / 1000).toFixed(0)}초 걸림`);
    }
    busy(false);
    es.close();
    loadRuns();
    refreshStatus();
  });
  // 'error'는 EventSource의 연결 오류 이름이라 서버 오류는 'failed'로 받는다 (연결 오류는 자동 재연결)
  on("failed", (d) => {
    showError(`작업 중 오류: ${d.message}`);
    stopTimer("");
    busy(false);
    es.close();
  });
}

// ---------------------------------------------------------------- 지난 진단
async function loadRuns() {
  try {
    const runs = await api("/api/runs?limit=15");
    $("#runs").innerHTML = runs.length
      ? runs.map((r) => `<li><button type="button" data-run="${esc(r.run_id)}">
          <span>${esc(r.title || "진단 미완료")}${r.mode === "sim" ? " (시뮬레이션)" : ""}</span>
          <time>${esc((r.started_at || "").replace("T", " ").slice(5, 16))}</time></button></li>`).join("")
      : `<li class="empty">아직 진단 기록이 없어요.</li>`;
  } catch { /* 무시 */ }
}

async function openRun(runId) {
  const r = await api(`/api/runs/${encodeURIComponent(runId)}`);
  resetView();
  r.findings.forEach((f) => { setNode(f.id, f.status, f.summary); renderRow(f); });
  const final = r.diagnoses.filter((d) => d.source === "final").pop()?.result;
  if (final) {
    renderVerdict(final);
    renderRx(final);
    if (final.ai) aiDone(final); else aiMessage("이 진단은 규칙 판정만 사용했어요.");
  }
  stopTimer(`${r.run.started_at.replace("T", " ")} 기록`);
  $("#go").textContent = "다시 진단";
}

// ---------------------------------------------------------------- 상태
async function refreshStatus() {
  try {
    status = await api("/api/status");
  } catch { return; }
  const chip = $("#chip-ai");
  chip.dataset.state = status.ai.state;
  chip.textContent = AI_KO[status.ai.state] || status.ai.state;
  chip.title = status.ai.detail || "";
  $("#ai-detail").textContent = `AI 상태: ${status.ai.detail || status.ai.state}${status.ai.warm_sec ? `, 예열 ${status.ai.warm_sec}초` : ""}`;
  if (status.ai.state === "warming" || status.ai.state === "unknown") setTimeout(refreshStatus, 4000);
}

async function init() {
  buildPath();
  const [st, cat] = await Promise.all([api("/api/status"), api("/api/catalog")]);
  status = st; catalog = cat;
  const sel = $("#mode");
  sel.innerHTML = (st.live_supported ? `<option value="live">이 PC 실제 검사</option>` : "")
    + st.scenarios.map((s) => `<option value="${s.id}">시뮬레이션 ${s.id} ${esc(s.desc)}</option>`).join("");
  if (!st.live_supported) $("#dev").open = true;
  $("#go").addEventListener("click", diagnose);
  $("#apply").addEventListener("click", askConfirm);
  $("#confirm-yes").addEventListener("click", startApply);
  $("#confirm-no").addEventListener("click", () => { $("#confirm").hidden = true; $("#rx-actions").hidden = false; });
  $("#rx-list").addEventListener("change", updateApply);
  $("#doc-copy").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("#doc-text").textContent); $("#doc-copy").textContent = "복사됨"; }
    catch { $("#doc-copy").textContent = "복사 안 됨, 직접 선택하세요"; }
  });
  $("#runs").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-run]");
    if (b) openRun(b.dataset.run).catch((err) => showError(err.message));
  });
  refreshStatus();
  loadRuns();
  if (st.busy) { busy(true); follow(st.busy); }
}

init().catch((e) => showError(`화면을 불러오지 못했어요: ${e.message}`));
