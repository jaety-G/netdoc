// 넷닥 화면. 외부 라이브러리 없음 (오프라인 동작).
// 처음 화면에서 무엇이 불편한지 고르면 자동 모드(A 연결 복구 / B 속도 개선)가 돌고,
// 서버가 보내는 이벤트(검사·AI 판단·처방·속도 측정)를 단계·기록·결과로 그린다.
"use strict";

const LABEL = {
  C01: "와이파이 장치", C02: "와이파이 연결", C03: "IP 주소", C04: "공유기 응답", C05: "인터넷 연결",
  C06: "주소 찾기 (DNS)", C07: "웹 사이트 열기", C08: "연결을 막는 PC 설정", C09: "최근 끊김", C10: "절전 설정",
};
const ST_KO = { normal: "정상", warning: "주의", problem: "문제", error: "확인 불가" };
const AI_KO = {
  unknown: "AI 확인 중", off: "AI 꺼짐, 규칙만 사용", no_model: "AI 모델 없음, 규칙만 사용", cold: "AI 대기 중",
  warming: "AI 준비 중", ready: "AI 준비됨", error: "AI 오류, 규칙만 사용",
};
const STEPS = {
  A: ["검사", "원인 찾기", "고치기", "다시 확인"],
  B: ["검사", "고장 고치기", "속도 재기", "하나씩 시도"],
  check: ["검사", "원인 찾기"],
  D: ["검사", "공유기 찾기", "옮겨 보기"],
  auto: ["증상 읽기·검사", "원인 찾기", "고치기", "다시 확인"],
  S: ["검사", "안양대 사이트 비교", "고치기·안내"],
  "campus-record": ["주변 공유기 찾기", "속도 재기", "저장"],
  "campus-recommend": ["주변 공유기 찾기", "지금 위치 추정", "갈 곳 고르기"],
};
const PHASE = { backup: "백업 중", apply: "적용 중", verify: "확인 중", restore: "되돌리는 중" };
const RX_DONE = {
  fixed: ["해결됨", "good"], enabled: ["켰음", "good"], no_effect: ["효과 없음", "back"], rolled_back: ["효과 없어 되돌림", "back"],
  failed: ["실패", "bad"], skipped: ["필요 없음", ""], guide: ["안내", ""], report: ["신고서 만듦", ""], reboot: ["재부팅 필요", "back"],
};

const $ = (s) => document.querySelector(s);
const aiWait = () => (status?.ai?.source === "gemini" ? "" : " (로컬 AI, 조금 걸려요)");   // Gemini는 몇 초
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const mbps = (x) => (x == null ? "-" : Number(x) >= 100 ? Math.round(x) : Number(x).toFixed(1).replace(/\.0$/, ""));

let catalog = {};
let status = null;
let es = null;
let clock = null;
let S = null;          // 이번 작업의 상태

async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { "Content-Type": "application/json", "X-NetDoc": "1", ...(opts.headers || {}) } });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) {
    const d = body.detail;
    throw new Error(typeof d === "string" ? d : d?.message || `요청 실패 (${r.status})`);
  }
  return body;
}

// ---------------------------------------------------------------- 맥박선

// ---------------------------------------------------------------- 화면 전환
function show(view) {
  $("#home").hidden = view !== "home";
  $("#session").hidden = view !== "session";
  $("#error").hidden = true;
}

function now(text) { $("#now").textContent = text; }

function startClock() {
  const t0 = Date.now();
  clearInterval(clock);
  const tick = () => {
    const s = Math.floor((Date.now() - t0) / 1000);
    $("#elapsed").textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  };
  tick();
  clock = setInterval(tick, 1000);
}

function steps(kind) {
  S.steps = STEPS[kind];
  $("#steps").innerHTML = S.steps.map((s, i) => `<li data-i="${i}">${esc(s)}</li>`).join("");
}

function step(i, state = "active") {
  document.querySelectorAll("#steps li").forEach((li) => {
    const j = Number(li.dataset.i);
    if (j < i && li.dataset.s !== "skip") li.dataset.s = "done";
    if (j === i) li.dataset.s = state;
  });
  S.step = i;
}

function finishSteps() {
  document.querySelectorAll("#steps li").forEach((li) => { if (li.dataset.s !== "skip") li.dataset.s = "done"; });
}

// ---------------------------------------------------------------- 진행 기록
function logRow(key, what, sub, st, kind) {
  let li = document.getElementById(`log-${key}`);
  if (!li) {
    li = document.createElement("li");
    li.id = `log-${key}`;
    li.innerHTML = `<span class="what"></span><span class="st"></span>`;
    $("#log").appendChild(li);
  }
  li.querySelector(".what").innerHTML = `${esc(what)}${sub ? `<small>${esc(sub)}</small>` : ""}`;
  const s = li.querySelector(".st");
  s.textContent = st || "";
  s.dataset.k = kind || "";
}

function rxName(id) { return catalog[id]?.name || id; }

// ---------------------------------------------------------------- 시작
async function start(kind, symptom = "", place = "") {
  const mode = $("#mode").value || "live";
  const body = { mode: mode === "live" ? "live" : "sim", sim: mode === "live" ? null : mode, use_llm: $("#use-llm").checked };
  if (symptom) body.symptom = symptom;
  S = { kind, step: 0, findings: {}, ai: [], checks: 0, report: null, final: null };
  $("#cancel").disabled = false;
  show("session");
  $("#monitor").dataset.state = "running";
  $("#monitor").dataset.tone = "ok";
  $("#verdict").hidden = true;
  $("#report").hidden = true;
  $("#ask").hidden = true;
  $("#ask").after($("#log"));          // 끝나면 '진행 기록' 접힌 칸으로 옮겼던 것을 다시 위로
  $("#log").innerHTML = "";
  $("#rows").innerHTML = "";
  S.meas = [];
  steps(kind);
  step(0);
  now("검사를 시작해요");
  startClock();
  try {
    const { job_id } = kind === "check"
      ? await api("/api/diagnose", { method: "POST", body: JSON.stringify(body) })
      : kind.startsWith("campus-")
        ? await api("/api/campus", { method: "POST", body: JSON.stringify({ ...body, kind: kind.slice(7), place }) })
        : await api("/api/auto", { method: "POST", body: JSON.stringify({ ...body, auto: kind }) });
    S.job = job_id;
    follow(job_id);
  } catch (e) {
    clearInterval(clock);
    show("home");
    fail(e.message);
  }
}

function fail(msg) {
  const el = $("#error");
  el.textContent = msg;
  el.hidden = false;
}

// ---------------------------------------------------------------- 이벤트
function follow(jobId) {
  if (es) es.close();
  es = new EventSource(`/api/jobs/${jobId}/events`);
  const on = (type, fn) => es.addEventListener(type, (ev) => { const m = JSON.parse(ev.data); fn(m.data, m); });

  on("check", (f) => {
    S.findings[f.id] = f;
    S.checks += 1;
    renderRows();
    const n = Object.keys(S.findings).length;
    if (S.rechecking) now(`다시 검사 중 (${Math.min(S.checks - S.recheckFrom, 10)}/10)`);
    else now(`검사 중 ${n}/10: ${LABEL[f.id]}`);
  });
  on("checks_done", (d) => {
    $("#llm-input").textContent = `AI에 넘긴 입력\n${d.llm_input || "(없음)"}`;
    if (S.kind === "B") { step(1); now("고장 찾는 중"); }
    else { step(1); now("원인을 찾고 있어요"); }
  });

  // ---- 검사만
  on("rule", (r) => { S.final = r; });
  on("ai_start", (d) => now(`AI가 보는 중 (약 ${d.estimate_sec}초)`));
  on("ai", (d) => S.ai.push({ title: "AI 진단", text: `${d.result.title}: ${d.result.cause}` }));
  on("ai_fail", (d) => S.ai.push({ title: "AI 답을 받지 못함", text: d.error || "규칙 판정으로 보여 드려요" }));

  // ---- 한 줄 증상: AI가 읽고 A/B를 고름
  on("auto_symptom_start", (d) => logRow("symptom", `증상: “${d.text}”`, d.ai ? "AI가 읽고 있어요 (검사와 동시에)" : "낱말로 고르는 중 (AI 없음)", "읽는 중", "run"));
  on("auto_symptom", (d) => {
    const name = d.mode === "A" ? "연결 복구" : "속도 개선";
    logRow("symptom", `증상: “${d.text}”`, `${name}로 진행해요. ${d.why || ""}`, d.source === "ai" ? "AI가 고름" : "낱말로 고름", "good");
    S.ai.push({ title: `증상을 읽고 ${name}를 고름`, text: d.why || "", more: (d.probes || []).length ? `먼저 볼 추가 검사: ${d.probes.join(", ")}` : "" });
    S.kind = d.mode;
    const at = S.step;
    steps(d.mode);
    step(at);
  });

  // ---- 캠퍼스 와이파이 지도
  on("campus_scan", () => { step(0); now("주변 공유기 찾는 중"); });
  on("campus_measure", () => { step(1); now("속도 재는 중"); });
  on("campus_locate", (d) => {
    step(1);
    logRow("campus-loc", "지금 위치 추정", d.known ? `${d.place} (닮은 정도 ${Math.round(d.sim * 100)}%)` : "기록이 없는 곳이에요", "", d.known ? "good" : "");
  });
  on("campus_ap", (d) => logRow("campus-ap", d.bssid ? `연결된 공유기: ${d.label || d.bssid.toUpperCase()}` : "와이파이에 연결되어 있지 않아요",
    d.bssid ? [d.bssid.toUpperCase(), d.ssid, bandText(d), `신호 ${d.quality ?? "-"}%`, `주변 공유기 ${d.aps}개`].filter(Boolean).join(", ") : `주변 공유기 ${d.aps}개`,
    d.bssid ? "수집" : "", d.bssid ? "good" : "warn"));
  on("cancelled", () => {
    clearInterval(clock);
    es.close();
    $("#monitor").dataset.state = "done";
    $("#monitor").dataset.tone = "warn";
    $("#f-log").appendChild($("#log"));
    verdict("취소했어요", "설정은 바꾸지 않았어요.", "warn");
    $("#report").hidden = false;
    ["#b-changed", "#b-reverted", "#b-limits", "#b-advice", "#b-doc"].forEach((s) => { $(s).hidden = true; });
    loadRuns();
  });
  on("campus_ai_start", () => { step(2); now(`AI가 갈 곳 고르는 중${aiWait()}`); });
  on("campus_pick", (d) => logRow("campus-pick", d.source === "ai" ? "AI가 고른 곳" : "가장 빠른 곳 (규칙)", `${d.go || "-"}: ${d.why}`, "", "good"));

  // ---- 안양대 사이트 비교
  on("school_start", (d) => { step(1); now(`${d.school} 사이트 여는 중`); });
  on("school_compare", (v) => {
    v.rows.forEach((r) => logRow(`school-${r.host}`, `안양대 ${r.name}`, r.host, r.kind === "ok" ? `열림 ${r.ms}ms` : r.kind_ko,
      r.kind === "ok" ? "good" : "bad"));
    logRow("school-outside", "바깥 사이트 (네이버·구글)", "", v.outside_ok ? "열림" : "안 열림", v.outside_ok ? "good" : "bad");
    logRow("school-verdict", "비교 결과", v.title, "", "");
  });
  on("school_fix", (d) => {
    if (d.phase === "apply") { step(2); logRow("school-fix", d.name, "학교 주소만 못 찾아 공용 DNS로 바꿔 보고 다시 열어 봐요", "시도 중", "run"); }
    else logRow("school-fix", "공용 DNS로 임시 변경", d.message, d.result === "kept" ? "해결됨" : d.result === "reverted" ? "되돌림" : "실패",
      d.result === "kept" ? "good" : "back");
  });

  // ---- A 연결 복구
  on("auto_ai_bg", (d) => logRow("ai-bg", "AI도 함께 원인을 따져 보는 중", d.why, "진행 중", "run"));
  on("auto_ai_cancel", (d) => {
    logRow("ai-bg", "AI도 함께 원인을 따져 보는 중", d.why, "필요 없어 멈춤", "");
    S.ai.push({ title: "규칙 처방으로 해결되어 미리 하던 AI 판단은 멈췄어요", text: "" });
  });
  on("auto_ai_start", (d) => {
    step(1);
    if (d.background) logRow("ai-bg", "AI도 함께 원인을 따져 보는 중", "처방이 듣지 않아 미리 따져 둔 판단을 이어서 써요", d.waiting ? "마무리 중" : "바로 씀", "run");
    now(d.background ? "AI가 미리 따져 둔 판단으로 이어서 고쳐요"
      : d.round > 1 ? "AI가 다시 따져 보는 중" : (d.why || `AI가 원인 찾는 중${aiWait()}`));
  });
  on("auto_probe_followup", (d) => {
    logRow(`follow-${d.stage}`, d.done ? "AI: 원인이 가려져 추가 검사는 여기까지" : "AI가 결과를 보고 이어서 고른 검사",
      d.done ? (d.finding || "") : `${d.names.join(", ")}. ${d.finding || ""}`, d.done ? "" : `${d.stage}단계`, "");
    S.ai.push(d.done ? { title: "추가 검사 마침", text: d.finding || "" }
      : { title: `${d.stage}단계 추가 검사`, text: d.finding || "", more: `이어서 볼 검사: ${d.names.join(", ")}` });
    if (!d.done) now(`추가 검사 중: ${d.names.join(", ")}`);
  });
  on("auto_guide_start", () => now(`AI가 안내문 쓰는 중${aiWait()}`));
  on("auto_guide", (d) => {
    logRow("guide", "AI가 원인을 찾음", d.title, "안내", "good");
    S.ai.push({ title: `AI가 찾은 원인: ${d.title}`, text: d.cause, more: (d.evidence || []).join(" / ") });
  });
  on("auto_probe_start", () => now(`AI가 원인 찾는 중${aiWait()}`));
  on("auto_probe_plan", (d) => {
    if (!d.ok) return;
    logRow("probe-plan", "AI가 고른 추가 검사", `${d.names.join(", ")}: ${d.why}`, "", "");
    S.ai.push({ title: "원인 후보", text: (d.hypotheses || []).join(" / "), more: `추가 검사: ${d.names.join(", ")}. ${d.why}` });
    now(`추가 검사 중: ${d.names.join(", ")}`);
  });
  on("auto_probe", (d) => {
    d.results.forEach((r) => logRow(`probe-${r.id}`, `추가 검사: ${r.name}`, r.text, d.stage > 1 ? `${d.stage}단계` : "완료", ""));
    S.ai.push({ title: d.stage > 1 ? `${d.stage}단계 추가 검사 결과` : "추가 검사 결과", text: d.results.map((r) => `${r.name}: ${r.text}`).join(" / ") });
    now(`AI가 다시 판단 중${aiWait()}`);
  });
  on("auto_probe_decided", (d) => {
    logRow("probe-decided", "추가 검사로 원인 확인", d.title, "확정", "good");
    S.ai.push({ title: `추가 검사로 원인 확인: ${d.title}`, text: d.cause });
  });
  on("auto_ai", (d) => {
    const r = d.result || {};
    const who = d.model ? (String(d.model).startsWith("gemini") ? " (Gemini)" : " (이 PC의 AI)") : "";
    S.ai.push(d.ok
      ? { title: `${d.round}라운드${who}: ${r.title}`, text: r.cause, more: (r.prescriptions || []).length ? `고른 처방: ${(r.prescriptions || []).map(rxName).join(", ")}` : "더 고를 처방이 없다고 판단" }
      : { title: `${d.round}라운드: AI 답을 받지 못함`, text: d.error || "규칙 판단으로 진행" });
  });
  on("auto_round", (d) => {
    step(S.kind === "B" ? 1 : 2);
    now(d.round > 1 ? `다시 시도해요: ${d.plan.map(rxName).join(", ")}` : `고치는 중: ${d.title}`);
    S.round = d.round;
    if (d.round === 1) S.cause = { title: d.title, cause: d.cause, source: d.source };
  });
  on("rx", (s) => {
    const key = `rx-${S.round || 0}-${s.rx}`;
    if (s.phase === "done") {
      const [label, kind] = RX_DONE[s.status] || [s.status_ko || s.status, ""];
      logRow(key, s.name, s.message, label, kind);
    } else if (s.phase) {
      logRow(key, s.name, "", PHASE[s.phase] || "진행 중", "run");
      now(`${s.name}: ${PHASE[s.phase] || "진행 중"}`);
    }
  });
  on("recheck_start", () => {
    if (S.kind === "A") step(3);
    S.rechecking = true;
    S.recheckFrom = S.checks;
    now("다시 검사하고 있어요");
  });
  on("confirm_request", ask);
  on("auto_confirm", (d) => logRow(`ask-${d.rx}`, rxName(d.rx), "", d.allowed ? "허락함" : "하지 않음", d.allowed ? "run" : ""));
  on("auto_done", () => { S.rechecking = false; });

  // ---- B 속도 개선
  on("speed_start", (d) => {
    S.rechecking = false;
    if (S.step < 2) { if (S.step === 1 && !S.round) document.querySelector('#steps li[data-i="1"]').dataset.s = "skip"; }
    step(2);
    now(d.metered ? "데이터 요금이 드는 망이라 다운로드 없이 재요" : "속도를 재고 있어요");
  });
  on("speed_measure", (d) => {         // 측정은 한 줄로: 마지막 값과 지금까지의 흐름
    const v = d.down_mbps != null ? `${mbps(d.down_mbps)}Mbps` : `연결 ${d.link_mbps ?? "-"}Mbps`;
    S.meas.push(`${d.label} ${v}`);
    logRow("measure", "속도 측정", S.meas.slice(-4).join(", "), v, "");
  });
  on("speed_retry", (d) => logRow(`retry-${d.label}`, `측정 다시: ${d.label}`, (d.errors || [])[0] || "", "작게 다시 잼", "back"));
  on("speed_bottleneck", (d) => { S.necks = d.bottlenecks; });
  on("speed_plan", (d) => {
    step(3);
    if (d.source === "ai") S.ai.push({ title: "설정 처방 순서", text: d.reason, more: d.order.map(rxName).join(" 다음 ") });
    const names = d.names || d.order.map(rxName);
    now(names.length ? `하나씩 시도해요: ${names.join(", ")}` : "시도할 것이 없어요");
  });
  on("speed_try", (d) => { logRow(`try-${d.key || d.rx}`, d.name, d.why, "시도 중", "run"); now(`${d.name} 시험 중`); });
  on("speed_result", (t) => {
    const map = { kept: ["남김", "good"], reverted: ["되돌림", "back"], skipped: ["필요 없음", ""], failed: ["실패", "bad"] };
    const [label, kind] = map[t.result] || [t.result, ""];
    logRow(`try-${t.key || t.rx}`, t.name, t.message, label, kind);
  });
  on("roam_release", (d) => logRow("roam-release", "공유기 고정 풀기",
    d.repinned ? d.why : d.released ? "Windows가 다시 알아서 더 나은 공유기로 옮겨 다닐 수 있게 했어요" : (d.why || ""),
    d.released ? "풀림" : d.repinned ? "다시 고정" : "실패", d.released ? "" : "back"));
  on("speed_skip", (d) => logRow("speed-skip", "속도 재기", d.reason, "건너뜀", "back"));

  // ---- D 더 좋은 공유기로 (실험)
  const apText = (a) => `${a.ssid || ""} ${a.bssid || ""} (${a.band || "?"}, 신호 ${a.quality ?? "-"}%)`;
  on("roam_scan", () => { if (S.kind === "D") step(1); now("주변 공유기 찾는 중"); });
  on("auto_detour_start", () => {
    logRow("detour", "다른 공유기로 우회", "이 PC로는 고칠 수 없는 문제라, 같은 와이파이의 다른 공유기에 붙어 봐요", "시도 중", "run");
    now("다른 공유기로 옮겨 보는 중");
  });
  on("roam_start", (d) => {
    logRow("roam-cur", "지금 공유기", apText(d.current), `후보 ${d.candidates.length}곳`, "");
    if (d.candidates.length) now(`공유기 ${d.candidates.length}곳 재는 중`);
  });
  on("roam_measure", (d) => logRow("roam-base", "지금 공유기에서 측정",
    d.works ? `다운로드 ${mbps(d.down_mbps)}Mbps, 외부 응답 ${d.ext_ms ?? "-"}ms` : "인터넷이 안 됨", d.works ? `${mbps(d.down_mbps)}Mbps` : "안 됨", d.works ? "" : "bad"));
  on("roam_try", (d) => { if (S.kind === "D") step(2); logRow(`roam-${d.ap.bssid}`, `옮겨 보기: ${d.ap.kind}`, apText(d.ap), "재는 중", "run"); now(`옮겨서 재는 중: ${d.ap.bssid}`); });
  on("roam_result", (t) => {
    const map = { kept: ["남김", "good"], reverted: ["되돌림", "back"], failed: ["실패", "bad"] };
    const [label, kind] = map[t.result] || [t.result, ""];
    logRow(`roam-${t.ap.bssid}`, `옮겨 보기: ${t.ap.kind}`, `${apText(t.ap)}. ${t.message}`, label, kind);
  });

  on("done", (d) => {
    clearInterval(clock);
    es.close();
    finishSteps();
    $("#f-log").appendChild($("#log"));  // 결과에 같은 내용이 나오므로 진행 기록은 접어 둔다
    if (d.kind === "auto") renderAuto(d.report);
    else if (d.kind === "campus") renderCampus(d.report);
    else renderCheck(d);
    if (d.cancelled) verdict("취소했어요", $("#b-changed").hidden ? "설정은 바꾸지 않았어요." : "취소하기 전에 바꾼 설정은 확인을 마쳤어요. 아래에서 볼 수 있어요.", "warn");
    if (d.kind === "campus" && !$("#campus-list").hidden) loadCampusList();
    loadRuns();
    refreshStatus();
    loadAiUsage();
  });
  on("failed", (d) => {
    clearInterval(clock);
    es.close();
    $("#monitor").dataset.state = "done";
    $("#monitor").dataset.tone = "bad";
    verdict("작업 중 오류가 났어요", d.message);
    $("#report").hidden = false;
  });
}

// ---------------------------------------------------------------- 확인 질문 (P22·P23)
function ask(d) {
  const box = $("#ask");
  $("#ask-title").textContent = `${d.name}을(를) 할까요?`;
  $("#ask-why").textContent = d.why;
  box.hidden = false;
  now("확인이 필요해요");
  let left = d.timeout_sec || 120;
  const tick = () => { $("#ask-left").textContent = `${left}초 뒤 자동으로 건너뛰어요.`; left -= 1; if (left < 0) close(); };
  const timer = setInterval(tick, 1000);
  tick();
  const close = () => { clearInterval(timer); box.hidden = true; };
  const answer = async (yes) => {
    close();
    try { await api(`/api/jobs/${S.job}/answer`, { method: "POST", body: JSON.stringify({ key: d.key, yes }) }); }
    catch (e) { fail(e.message); }
  };
  $("#ask-yes").onclick = () => answer(true);
  $("#ask-no").onclick = () => answer(false);
  $("#ask-yes").focus();
}

// ---------------------------------------------------------------- 결과
function verdict(title, sub, tone = "ok") {
  $("#monitor").dataset.state = "done";
  $("#monitor").dataset.tone = tone;
  $("#v-title").textContent = title;
  $("#v-sub").textContent = sub || "";
  $("#verdict").hidden = false;
}

function list(id, items) {
  const sec = $(id);
  sec.hidden = !items.length;
  sec.querySelector("ul").innerHTML = items.map((x) =>
    `<li>${esc(x.name)}${x.rx ? `<span class="id">${esc(x.rx)}</span>` : ""}${x.sub ? `<small>${esc(x.sub)}</small>` : ""}</li>`).join("");
}

function renderRoam(d) {
  const ap = (a) => `${a.ssid || ""} ${a.bssid || ""} (${a.band || "?"}, 신호 ${a.quality ?? "-"}%)`;
  const tone = d.moved ? "ok" : (d.trials && d.trials.length ? "ok" : "warn");
  verdict(d.moved ? "더 좋은 공유기로 옮겼어요" : "지금 공유기가 가장 좋아요", d.summary, tone);
  renderGrade(null);
  const speedEl = $("#v-speed");
  const b = d.before?.down_mbps, a = d.after?.down_mbps;
  speedEl.hidden = !(d.moved && a != null);
  if (!speedEl.hidden) {
    speedEl.innerHTML = b != null
      ? `<span class="from">${mbps(b)}</span><span class="to-arrow">→</span>${mbps(a)}<span class="unit">Mbps</span><span class="label">다운로드 속도, 옮기기 전 → 후</span>`
      : `${mbps(a)}<span class="unit">Mbps</span><span class="label">옮긴 공유기의 다운로드 속도 (전에는 인터넷이 안 됐어요)</span>`;
  }
  list("#b-changed", d.moved ? [{ name: "공유기를 옮김", sub: `${ap(d.before.ap)} → ${ap(d.after.ap)}` }] : []);
  list("#b-reverted", (d.trials || []).filter((t) => t.result !== "kept").map((t) => ({ name: ap(t.ap), sub: t.message })));
  list("#b-limits", []);
  list("#b-advice", []);
  $("#b-doc").hidden = true;
  S.ai.push({ title: "이 기능은 AI 없이 실제로 붙어서 잰 값으로 골라요 (실험 기능)", text: "" });
  renderAI(null, null);
  $("#report").hidden = false;
}

const LEVEL = { fast: "빠름", normal: "보통", slow: "느림" };

// 속도 등급: 이 와이파이에서 실제로 나온 속도 기준 (modes/grade.py)
function renderGrade(g) {
  const el = $("#v-grade");
  el.hidden = !g || !g.text;
  if (el.hidden) return;
  const where = esc(g.ssid || "이 와이파이");
  if (!g.sure) { el.innerHTML = `${where}<small>${esc(g.text)}</small>`; return; }
  const was = g.before && g.before !== g.after
    ? `<strong class="was" data-level="${g.before}">${LEVEL[g.before]}</strong><span class="arrow">→</span>` : "";
  el.innerHTML = `${where}에서 ${was}<strong data-level="${g.after}">${LEVEL[g.after]}</strong>`
    + `<small>이곳에서 잘 나올 때 약 ${mbps(g.ref_mbps)}Mbps 기준${g.usage ? `, ${esc(g.usage)}` : ""}</small>`;
}

function renderCampus(rep) {
  renderGrade(null);
  $("#v-speed").hidden = true;
  ["#b-changed", "#b-reverted", "#b-limits", "#b-advice"].forEach((id) => list(id, []));
  if (rep.campus === "record") {
    const r = rep.record;
    verdict(`기록했어요: ${r.place}`,
      `연결된 공유기: ${r.bssid ? `${rep.label || r.bssid.toUpperCase()}${bandText(r) ? ` (${bandText(r)})` : ""}` : "없음 (연결 안 됨)"}, `
      + `다운로드 ${r.down_mbps != null ? mbps(r.down_mbps) + "Mbps" : "측정 못 함"}, 이 장소 ${rep.place_records}번째 기록`, "ok");
    const near = rep.nearby || [];
    $("#doc-title").textContent = `연결할 수 있는 와이파이 (${near.length}개)`;
    $("#doc-hint").textContent = "";
    $("#doc-text").textContent = [
      "SSID  BSSID  (* 지금 연결된 공유기)",
      ...near.map((a) => `${a.current ? "*" : "-"} ${a.ssid || "(숨긴 와이파이)"}  ${a.bssid.toUpperCase()}`),
    ].join("\n");
    $("#doc-copy .lbl").textContent = "복사"; $("#doc-copy").title = "복사";
    $("#b-doc").hidden = !near.length && !r.bssid;
  } else {
    const p = rep.pick || {}, loc = rep.locate || {};
    if (!rep.records) verdict("아직 기록이 없어요", "장소 이름을 적고 '여기 기록'을 눌러 주세요.", "warn");
    else if (rep.stay) verdict("지금 자리가 가장 좋아요", p.why, "ok");
    else verdict(`${p.go}(으)로 가 보세요`, p.why, "ok");
    const lines = [`지금 위치: ${loc.known ? `${loc.place} (닮은 정도 ${Math.round(loc.sim * 100)}%)` : "기록이 없는 곳"}`, "",
      "장소별 기록 (빠른 순)",
      ...(rep.places || []).map((s) => `- ${s.place}: ${s.down_mbps != null ? mbps(s.down_mbps) + "Mbps" : "-"}, 신호 ${s.school_quality ?? "-"}%, ${s.n}번 기록 (${s.periods.join("/")})`
        + (s.near != null ? `, 가까움 ${Math.round(s.near * 100)}%` : ""))];
    if ((p.tips || []).length) lines.push("", "조언", ...p.tips.map((x) => `- ${x}`));
    $("#doc-title").textContent = "캠퍼스 와이파이 지도";
    $("#doc-text").textContent = lines.join("\n");
    $("#doc-hint").textContent = p.source === "ai"
      ? `${String(p.model || "").startsWith("gemini") ? "Gemini" : "AI"}가 골랐어요.`
      : "기록 중 가장 빠른 곳이에요.";
    $("#doc-copy .lbl").textContent = "복사"; $("#doc-copy").title = "복사";
    $("#b-doc").hidden = !rep.records;
    if (p.source === "ai") S.ai.push({ title: `AI 추천: ${p.go}`, text: p.why });
  }
  renderAI(null, null);
  $("#report").hidden = false;
  loadCampusCount();
  $("#again").focus();
}

// 공유기 주파수·채널 ("5GHz 36채널")
const bandText = (a) => [a?.band, a?.channel ? `${a.channel}채널` : ""].filter(Boolean).join(" ");

// 모은 와이파이 기록 보기 (캠퍼스 지도): 장소, 공유기 이름, 속도, 신호, 주변 공유기 수, 지우기
async function loadCampusList() {
  try {
    const d = await api("/api/campus/places");
    const groups = d.groups || [];
    $("#campus-empty").hidden = groups.length > 0;
    const when = (s) => esc(String(s || "").replace("T", " ").slice(5, 16));
    $("#campus-rows").innerHTML = groups.map((g) => `<tr class="place-row"><th colspan="5">${esc(g.place)}<small>마지막 기록 ${when(g.last_at)}</small></th></tr>`
      + g.aps.map((a) => `<tr>
        <td>${esc(a.label || (a.bssid ? "이름 없음" : "연결 안 됨"))}<small>${a.bssid ? esc(a.bssid.toUpperCase()) : "-"}${a.ssid ? `, ${esc(a.ssid)}` : ""}</small></td>
        <td class="num">${a.down_mbps != null ? mbps(a.down_mbps) + "Mbps" : "-"}</td>
        <td class="num">${a.quality != null ? a.quality + "%" : "-"}</td>
        <td class="num">${a.n}번</td>
        <td><button type="button" class="secondary del" data-ids="${a.ids.join(",")}" title="이 공유기 기록 ${a.n}개 지우기"><svg class="ic" width="18" height="18" aria-hidden="true"><use href="#i-trash"/></svg><span class="lbl">이 공유기 기록 ${a.n}개 지우기</span></button></td>
      </tr>`).join("")).join("");
    $("#campus-rows").querySelectorAll(".del").forEach((b) => { b.onclick = () => deleteRecord(b); });
  } catch (e) { fail(e.message); }
}

async function deleteRecord(b) {
  if (b.dataset.armed !== "1") {            // 한 번 더 눌러야 지움 (되돌릴 수 없음)
    b.dataset.armed = "1";
    const was = b.title;
    b.title = "한 번 더 누르면 지워요";
    b.querySelector(".lbl").textContent = "한 번 더 누르면 지워요";
    setTimeout(() => { if (b.isConnected) { b.dataset.armed = ""; b.title = was; b.querySelector(".lbl").textContent = was; } }, 4000);
    return;
  }
  try {
    for (const id of b.dataset.ids.split(",").filter(Boolean)) await api(`/api/campus/records/${id}`, { method: "DELETE" });
    await loadCampusList();
    loadCampusCount();
  } catch (e) { fail(e.message); }
}

async function cancelJob() {
  if (!S?.job) return;
  $("#cancel").disabled = true;
  try {
    const r = await api(`/api/jobs/${S.job}/cancel`, { method: "POST" });
    now(r.changing ? "멈추는 중: 지금 바꾸는 설정은 확인까지 마치고 멈춰요" : "멈추는 중");
  } catch (e) { $("#cancel").disabled = false; fail(e.message); }
}

async function loadCampusCount() {
  try {
    const d = await api("/api/campus/places");
    $("#campus-count").textContent = d.records.length
      ? `${d.places.length}곳 기록됨`
      : "";
  } catch { /* 없어도 됨 */ }
}

function renderSchool(rep) {
  const s = rep.school, v = s.after, fixed = (s.fix || {}).result === "kept";
  const tone = v.kind === "all_ok" || fixed ? "ok" : "warn";
  verdict(fixed ? "고쳤어요" : v.title, fixed ? `${s.before.title}. ${s.fix.message}` : v.cause, tone);
  renderGrade(null);
  $("#v-speed").hidden = true;
  list("#b-changed", fixed ? [{ name: "공용 DNS로 임시 변경", rx: "P19", sub: s.fix.message }] : []);
  list("#b-reverted", s.fix && !fixed ? [{ name: "공용 DNS로 임시 변경", rx: "P19", sub: s.fix.message }] : []);
  list("#b-limits", ["school_down", "school_partial", "school_dns_down", "outside_down"].includes(v.kind)
    ? [{ name: "학교 쪽 문제라 이 PC에서 고칠 수 없어요", sub: v.advice }] : []);
  list("#b-advice", []);
  const lines = [`${v.school} 사이트 ${v.school_ok}/${v.school_n} 열림, 바깥 사이트 ${v.outside_ok ? "정상" : "안 됨"}`, "",
    ...v.rows.map((r) => `- ${r.name} (${r.host}): ${r.kind_ko}${r.kind === "ok" && r.ms ? ` ${r.ms}ms` : ""}`)];
  const g = s.ai_guide;
  if (g) lines.push("", `할 일 (${String(g.model || "").startsWith("gemini") ? "Gemini" : "AI"}가 쓴 안내)`, ...(g.steps || []).map((x, i) => `${i + 1}. ${x}`));
  else if (!fixed) lines.push("", v.advice);
  $("#doc-title").textContent = "안양대 사이트 비교";
  $("#doc-text").textContent = lines.join("\n");
  $("#doc-hint").textContent = "전산실에 문의할 때 그대로 보여 주세요.";
  $("#doc-copy .lbl").textContent = "복사"; $("#doc-copy").title = "복사";
  $("#b-doc").hidden = false;
  if (g) S.ai.push({ title: `AI가 쓴 안내: ${g.title}`, text: g.cause });
  renderAI(rep.repair, null);
  $("#report").hidden = false;
  $("#again").focus();
}

function renderAuto(rep) {
  if (rep.roam) { renderRoam(rep.roam); return; }
  if (rep.school) { renderSchool(rep); return; }
  const r = rep.repair, sp = rep.speed;
  let title, sub = "", tone = "ok";
  if (r && r.outcome === "ai_guide" && r.ai_guide) {
    title = "원인을 찾았어요";
    sub = `${r.ai_guide.title}. ${r.ai_guide.cause} 넷닥이 자동으로 고칠 수 없는 설정이라, AI가 쓴 방법대로 직접 확인해 주세요.`;
    tone = "warn";
  } else if (r && r.outcome === "detour") {
    title = "다른 공유기로 옮겨 다시 연결했어요";
    sub = `${r.after.title}: 이 PC로는 고칠 수 없는 문제라, 같은 와이파이의 다른 공유기로 옮겼어요. ${r.detour.summary}`;
  } else if (r && r.outcome !== "normal") {
    const o = r.outcome;
    if (o === "resolved") { title = "고쳤어요"; sub = `${r.before.title}. ${r.before.cause}`; }
    else if (o === "reboot") { title = "PC를 다시 시작하면 끝나요"; sub = "네트워크 설정을 초기화했어요. 다시 시작해야 적용돼요."; tone = "warn"; }
    else if (r.after.fixable === false) { title = "PC에서는 고칠 수 없는 문제예요"; sub = `${r.after.title}. ${r.after.cause}`; tone = "warn"; }
    else if (o === "guide" && r.symptom) { title = "원인을 찾았어요"; sub = `${r.after.title}. ${r.after.cause} ${r.after.explain || ""}`; tone = "warn"; }
    else if (o === "guide" && r.after.status === "주의") { title = "인터넷은 정상이에요"; sub = `참고: ${r.after.title}. ${r.after.explain || ""}`; tone = "warn"; }
    else if (o === "guide") { title = "직접 확인이 필요해요"; sub = `${r.after.title}. ${r.after.cause}`; tone = "warn"; }
    else { title = "아직 고치지 못했어요"; sub = `${r.after.title}. ${r.after.cause}`; tone = "bad"; }
    if (o === "resolved" && r.after.status === "주의") sub += ` 참고: ${r.after.title}.`;
  } else if (r && !sp) {
    title = "연결에 문제가 없어요";
    if (r.after.status === "주의") { sub = `참고: ${r.after.title}. ${r.after.explain || ""}`; tone = "warn"; }
    else if (r.symptom) sub = `검사로는 문제를 못 찾았어요.${r.ai_note ? ` AI 의견: ${r.ai_note.explain || r.ai_note.cause || ""}` : ""}`;
    else sub = "느리다면 '인터넷이 느려요'를 눌러 보세요.";
  }
  const speedEl = $("#v-speed");
  speedEl.hidden = true;
  renderGrade(sp?.grade);
  if (sp) {
    const b = sp.before.down_mbps, a = sp.after.down_mbps, kept = sp.kept.length > 0;
    if (!title) {
      if (kept) title = "빨라졌어요";
      else if (sp.bottlenecks.some((n) => !n.fixable)) { title = "PC 쪽에서는 더 빠르게 할 곳이 없어요"; tone = "warn"; }
      else title = "이미 충분히 빨라요";
    } else if (kept) title = "고치고 빨라졌어요";
    if (b != null && a != null && kept) {
      speedEl.innerHTML = `<span class="from">${mbps(b)}</span><span class="to-arrow">→</span>${mbps(a)}<span class="unit">Mbps</span>`
        + `<span class="label">다운로드 속도, 바꾸기 전 → 후</span>`;
      speedEl.hidden = false;
    } else if (a != null) {
      speedEl.innerHTML = `${mbps(a)}<span class="unit">Mbps</span><span class="label">지금 다운로드 속도</span>`;
      speedEl.hidden = false;
    } else if (sp.metered) {
      sub = (sub ? sub + " " : "") + "데이터 요금이 드는 망이라 다운로드 없이 와이파이 연결 속도로만 판단했어요.";
    }
    if (!sub && !kept) sub = sp.summary;
  }
  verdict(title, sub, tone);

  const changed = [...(r?.kept || []).map((k) => ({ name: k.name, rx: k.rx })),
    ...(sp?.kept || []).map((k) => ({ name: k.name, rx: k.key?.startsWith("AP-") ? "" : k.rx, sub: k.message }))];
  const reverted = [...(r?.reverted || []).map((k) => ({ name: k.name, rx: k.rx })),
    ...(sp?.reverted || []).map((k) => ({ name: k.name, rx: k.key?.startsWith("AP-") ? "" : k.rx, sub: k.message }))];
  const limits = (sp?.bottlenecks || []).filter((n) => !n.fixable).map((n) => ({ name: n.text }));
  if (r && r.after.fixable === false && !["normal", "detour"].includes(r.outcome)) limits.push({ name: `${r.after.title}: ${r.after.explain || r.after.cause}` });
  if (r?.detour && !r.detour.moved) limits.push({ name: `다른 공유기로도 옮겨 봤지만 나아지지 않았어요. ${r.detour.summary}` });
  if (r?.detour?.moved) changed.push({ name: "다른 공유기로 옮김", sub: r.detour.summary });
  list("#b-changed", changed);
  list("#b-reverted", reverted);
  list("#b-limits", limits);
  list("#b-advice", []);
  let doc = (r?.guides || []).find((g) => g.text);
  if (r?.ai_guide) {
    const g = r.ai_guide;
    doc = { name: "직접 고치는 방법 (AI가 쓴 안내)",
      text: [`원인: ${g.title}`, g.cause, "", "근거", ...(g.evidence || []).map((x) => `- ${x}`), "", "고치는 방법",
        ...(g.steps || []).map((x, i) => `${i + 1}. ${x}`), "",
        "※ AI가 검사 결과를 보고 쓴 안내예요. 학교·회사에서 일부러 만든 설정일 수 있으니 확실하지 않으면 관리자에게 물어보세요."].join("\n") };
  }
  $("#b-doc").hidden = !doc;
  if (doc) {
    $("#doc-title").textContent = doc.name;
    $("#doc-text").textContent = doc.text;
    $("#doc-hint").textContent = r?.ai_guide ? "검사로 확인한 것만 근거로 썼어요." : "";
    $("#doc-copy .lbl").textContent = "복사"; $("#doc-copy").title = "복사";
  }
  renderAI(r, sp);
  $("#report").hidden = false;
  $("#again").focus();
}

function renderCheck(d) {
  const tone = d.status === "정상" ? "ok" : d.status === "주의" ? "warn" : "bad";
  verdict(d.status === "정상" ? "연결에 문제가 없어요" : d.title, d.status === "정상" ? "검사 10가지 모두 정상이에요." : `${d.cause} ${d.explain || ""}`, tone);
  $("#v-speed").hidden = true;
  renderGrade(null);
  list("#b-changed", []);
  list("#b-reverted", []);
  list("#b-limits", d.fixable === false && d.status !== "정상" ? [{ name: d.explain || d.cause }] : []);
  const rx = [...new Set([...(d.prescriptions || []), ...(d.rule?.prescriptions || [])])];
  list("#b-advice", d.fixable !== false ? rx.map((id) => ({ name: rxName(id), rx: id, sub: catalog[id]?.cause })) : []);
  if (rx.length && d.fixable !== false) {
    $("#b-advice ul").insertAdjacentHTML("beforeend", `<li><small>고치려면 처음으로 돌아가 '인터넷이 안 돼요'를 누르세요.</small></li>`);
  }
  $("#b-doc").hidden = true;
  if (d.ai) S.ai.push({ title: `AI 진단: ${d.ai.title}`, text: d.ai.cause, more: d.ai.agree_root ? "규칙과 같은 원인" : "규칙과 다른 원인" });
  renderAI(null, null);
  $("#report").hidden = false;
}

function renderAI(r, sp) {
  const items = [...S.ai];
  if (!items.length) {
    const why = r && r.rounds?.length && r.rounds.every((x) => x.source === "rule")
      ? "원인이 분명해서 규칙으로 고쳤어요."
      : "AI가 판단할 일이 없었어요.";
    items.push({ title: why, text: "" });
  }
  $("#ai-list").innerHTML = items.map((x) =>
    `<li><b>${esc(x.title)}</b>${x.text ? `<small>${esc(x.text)}</small>` : ""}${x.more ? `<small>${esc(x.more)}</small>` : ""}</li>`).join("");
}

function renderRows() {
  $("#rows").innerHTML = Object.keys(S.findings).sort().map((id) => {
    const f = S.findings[id];
    return `<tr><td>${esc(LABEL[id])}</td><td><span class="st ${f.status}">${ST_KO[f.status] || ""}</span></td><td>${esc(f.summary)}</td></tr>`;
  }).join("");
}

// ---------------------------------------------------------------- 지난 기록, 상태
async function loadRuns() {
  try {
    const runs = await api("/api/runs?limit=10");
    $("#runs").innerHTML = runs.length
      ? runs.map((r) => `<li><span>${esc(r.title || "검사")}${r.mode === "sim" ? " (시뮬레이션)" : ""}</span>`
        + `<span>${esc((r.started_at || "").replace("T", " ").slice(5, 16))}</span></li>`).join("")
      : "<li><span>아직 기록이 없어요</span></li>";
  } catch { /* 기록은 없어도 됨 */ }
}

async function refreshStatus() {
  try {
    status = await api("/api/status");
    const a = status.ai || {};
    $("#ai").dataset.state = a.state || "unknown";
    $("#ai-text").textContent = (AI_KO[a.state] || "AI") + (a.source === "gemini" ? " (Gemini)" : "");
    $("#ai-detail").textContent = a.detail || "";
    $("#privacy").textContent = a.source === "gemini"
      ? "기록은 이 PC에만 남아요. AI 판단에는 검사 요약(공유기 주소, IP, DNS 포함)을 Gemini로 보내요."
      : "기록은 이 PC에만 남아요. 속도 측정에만 speed.cloudflare.com을 써요.";
  } catch { /* 서버가 잠깐 바쁠 수 있음 */ }
}

async function loadAiUsage() {
  try {
    const u = await api("/api/ai/usage");
    const g = u.by_source.gemini, l = u.by_source.local;
    const sec = (ms) => ms != null ? `${(ms / 1000).toFixed(1)}초` : "-";
    const line = (name, s) => `${name} ${s.ok}번${s.calls > s.ok ? ` (실패 ${s.calls - s.ok}번)` : ""}, 평균 ${sec(s.avg_ms)}`;
    const fb = Object.entries(u.fallbacks || {}).map(([k, v]) => `${k} ${v}번`).join(", ");
    $("#ai-usage-sum").textContent = !u.total ? "아직 AI를 쓴 기록이 없어요."
      : `${line("Gemini", g)}. ${line("로컬", l)}.${u.gemini_share != null ? ` Gemini 비율 ${u.gemini_share}%.` : ""}${fb ? ` 로컬로 넘긴 이유: ${fb}.` : ""}`;
    $("#ai-usage-table").hidden = !u.recent.length;
    $("#ai-usage-rows").innerHTML = u.recent.map((r) => `<tr>
      <td>${esc(String(r.created_at || "").slice(5, 16).replace("T", " "))}</td>
      <td>${esc(u.purpose_ko[r.purpose] || r.purpose || "기타")}</td>
      <td>${r.source === "gemini" ? "Gemini" : "로컬"}<small>${esc(r.model || "")}</small></td>
      <td class="num">${sec(r.ms)}</td>
      <td>${r.ok ? "성공" : "실패"}${r.fallback ? `<small>${esc(r.fallback)}</small>` : ""}${!r.ok && r.error ? `<small>${esc(r.error.slice(0, 60))}</small>` : ""}</td>
    </tr>`).join("");
  } catch { /* 집계를 못 읽어도 진단은 됨 */ }
}

async function loadExtAi() {
  try {
    const s = await api("/api/ai/settings");
    if (s.unsupported) { $("#ext-form").hidden = true; return; }
    $("#ext-on").checked = s.external !== false;
    $("#ext-key").placeholder = s.has_key ? `저장됨 (${s.key})` : "AIza…";
    $("#ext-state").textContent = !s.has_key ? "키가 없어 이 PC의 AI만 써요."
      : s.disabled_reason ? `외부 AI를 못 써요: ${s.disabled_reason}`
      : !s.external ? "외부 AI를 껐어요. 이 PC의 AI만 써요."
      : s.resting_sec ? `Gemini에 닿지 않아 ${s.resting_sec}초 동안 이 PC의 AI를 써요.`
      : `Gemini 사용 중${s.model ? ` (${s.model})` : ""}. 인터넷이 안 되면 이 PC의 AI로 바꿔요.`;
  } catch { /* 설정을 못 읽어도 진단은 됨 */ }
}

async function init() {
  $("#cancel").onclick = cancelJob;
  $("#campus-list-btn").onclick = () => {
    const open = $("#campus-list").hidden;
    $("#campus-list").hidden = !open;
    $("#campus-list-btn").setAttribute("aria-expanded", String(open));
    if (open) loadCampusList();
  };
  try {
    const [st, cat] = await Promise.all([api("/api/status"), api("/api/catalog")]);
    status = st;
    catalog = cat;
  } catch (e) {
    fail(`넷닥 서버에 연결하지 못했어요. 넷닥을 다시 실행해 주세요. (${e.message})`);
    return;
  }
  const opts = [];
  if (status.live_supported) opts.push(`<option value="live">이 PC (실제 검사)</option>`);
  for (const s of status.scenarios || []) opts.push(`<option value="${esc(s.id)}">${esc(s.id)} 시뮬레이션: ${esc(s.desc)}</option>`);
  $("#mode").innerHTML = opts.join("");
  if (!status.live_supported) $(".dev").open = true;
  refreshStatus();
  loadRuns();
  setInterval(() => { if (!es || es.readyState === 2) refreshStatus(); }, 10000);

  document.querySelectorAll(".choice").forEach((b) => b.addEventListener("click", () => start(b.dataset.auto)));
  $("#check-only").addEventListener("click", () => start("check"));
  loadExtAi();
  loadAiUsage();
  loadCampusCount();
  $("#campus-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const place = $("#place").value.trim();
    if (!place) { $("#place").focus(); return; }
    start("campus-record", "", place);
  });
  $("#campus-go").addEventListener("click", () => start("campus-recommend"));
  $("#ext-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = { external: $("#ext-on").checked };
    const k = $("#ext-key").value.trim();
    if (k) body.gemini_key = k;
    $("#ext-state").textContent = k ? "키를 확인하고 있어요…" : "저장하고 있어요…";
    try {
      const r = await api("/api/ai/settings", { method: "POST", body: JSON.stringify(body) });
      $("#ext-key").value = "";
      await loadExtAi();
      if (r.test && !r.test.ok) $("#ext-state").textContent += ` (확인: ${r.test.message})`;
      refreshStatus();
    } catch (err) { $("#ext-state").textContent = err.message; }
  });
  $("#symptom-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const text = $("#symptom").value.trim();
    if (!text) { $("#symptom").focus(); return; }
    start("auto", text);
  });
  $("#again").addEventListener("click", () => { show("home"); document.querySelector(".choice").focus(); });
  $("#doc-copy").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("#doc-text").textContent); $("#doc-copy .lbl").textContent = "복사했어요"; $("#doc-copy").title = "복사했어요"; }
    catch { fail("복사하지 못했어요. 글을 직접 선택해 복사해 주세요."); }
  });
}

init();
