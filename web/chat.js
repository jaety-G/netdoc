// 넷닥 비서 화면: 강의실 버튼, 진행 중인 작업, 대화. ($, esc, api는 app.js)
const CH = { last: 0, sending: false, status: null, seen: new Set(), timer: null, simPlaces: "" };
const SRC_KO = { gemini: "Gemini", local: "로컬 AI", rule: "규칙", ai: "AI" };
const NOTE_KINDS = new Set(["step", "warn", "done", "notify", "log", "release"]);
const DAY = "월화수목금토일";

function showView(v) {
  $("#view-chat").hidden = v !== "chat";
  $("#view-fix").hidden = v !== "fix";
  $("#tab-chat").setAttribute("aria-pressed", String(v === "chat"));
  $("#tab-fix").setAttribute("aria-pressed", String(v === "fix"));
  try { localStorage.setItem("netdoc.view", v); } catch { /* 저장 못 해도 됨 */ }
}

// ---------------------------------------------------------------- 강의실
function renderRooms(rooms) {
  const box = $("#rooms");
  box.querySelectorAll(".room").forEach((b) => b.remove());
  const add = $("#room-add");
  for (const r of rooms) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "room";
    b.title = `${r.name}에서 가장 알맞은 공유기에 연결`;
    b.setAttribute("aria-current", String(!!r.here));
    b.textContent = r.name;
    b.addEventListener("click", () => pressRoom(r, b));
    box.insertBefore(b, add);
  }
}

async function pressRoom(r, b) {
  b.disabled = true;
  try {
    await api(`/api/assist/rooms/${r.id}/connect`, { method: "POST", body: JSON.stringify({ goal: "stable" }) });
    pollSoon();
  } catch (e) { note(e.message, "warn"); }
  setTimeout(() => { b.disabled = false; }, 2500);
}

// ---------------------------------------------------------------- 지금 연결, 작업
function renderConn(st) {
  const c = st.current || {};
  const parts = [];
  if (c.connected) {
    parts.push(`${esc(c.ssid)} ${esc(c.band || "")} …${esc(String(c.bssid || "").slice(-5).toUpperCase())}`);
    parts.push(`<span class="tag">신호 ${esc(c.quality ?? "-")}%</span>`);
    if (st.pinned) parts.push(`<span class="tag" data-tone="ok">고정</span>`);
    if (st.guarding) parts.push(`<span class="tag" data-tone="ok">지키는 중</span>`);
  } else {
    parts.push(`와이파이 연결 안 됨`);
  }
  if (st.here) parts.unshift(`<b>${esc(st.here)}</b>`);
  $("#conn").innerHTML = parts.join(" ");
}

function renderTasks(tasks) {
  const ul = $("#tasks");
  const act = (tasks || []).filter((t) => t.status === "waiting" || t.status === "running");
  ul.innerHTML = act.map((t) => `
    <li class="task" data-status="${esc(t.status)}">
      <p class="what"><b>${t.status === "waiting" ? "기다리는 중" : "하는 중"}</b><span>${esc(t.text)}</span></p>
      <button type="button" class="secondary" data-cancel="${esc(t.id)}" title="이 작업 취소"><svg class="ic" width="18" height="18" aria-hidden="true"><use href="#i-x"/></svg><span class="lbl">이 작업 취소</span></button>
    </li>`).join("");
  ul.querySelectorAll("[data-cancel]").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    try { await api(`/api/assist/tasks/${b.dataset.cancel}/cancel`, { method: "POST" }); } catch (e) { note(e.message, "warn"); }
    refreshAssist();
  }));
}

// ---------------------------------------------------------------- 대화
function meta(d) {
  if (!d || !d.source) return "";
  const s = SRC_KO[d.source] || d.source;
  const sec = d.ms != null && d.source !== "rule" ? `, ${(d.ms / 1000).toFixed(1)}초` : "";
  return `<p class="meta">${esc(s)}${sec}</p>`;
}

function msgEl(m) {
  const d = m.data || {};
  const li = document.createElement("li");
  li.dataset.id = m.id;
  if (m.role === "user") {
    li.className = "msg user";
    li.innerHTML = `<p>${esc(m.text)}</p>`;
    return li;
  }
  if (d.task && NOTE_KINDS.has(d.kind)) {
    li.className = "msg note";
    li.dataset.kind = d.kind;
    li.innerHTML = `<p>${esc(m.text)}</p>`;
    return li;
  }
  li.className = "msg assistant";
  let html = `<p>${esc(m.text)}</p>`;
  if (d.plan_text && !m.text.includes(d.plan_text)) html += `<p class="plan">${esc(d.plan_text)}</p>`;
  if (d.timetable) {
    html += `<table><tbody>${d.timetable.map((r) => `<tr><td>${DAY[r.day]}</td><td class="num">${esc(r.start)}~${esc(r.end)}</td><td>${esc(r.subject)}</td><td>${esc(r.room)}</td></tr>`).join("")}</tbody></table>`;
    html = html.replace(/\n[^<]*?(?=<\/p>)/, "");          // 표로 보여 주니 글 속 목록은 뺌
  }
  const qs = d.quick || [];
  if (qs.length) {
    html += `<div class="answers">${qs.map((q, i) => `<button type="button" class="chip${d.confirm && i === 0 ? " yes" : ""}" data-q="${esc(q)}">${esc(q)}</button>`).join("")}</div>`;
  }
  html += meta(d);
  li.innerHTML = html;
  li.querySelectorAll("[data-q]").forEach((b) => b.addEventListener("click", async () => {
    li.querySelectorAll("[data-q]").forEach((x) => { x.disabled = true; });
    if (d.confirm) {
      const yes = b === li.querySelector("[data-q]");
      appendMine(b.dataset.q);
      try { await api("/api/assist/confirm", { method: "POST", body: JSON.stringify({ id: d.confirm, yes }) }); }
      catch (e) { note(e.message, "warn"); }
      pollSoon();
    } else {
      send(b.dataset.q);
    }
  }));
  return li;
}

function appendMine(text) {
  const li = document.createElement("li");
  li.className = "msg user pending";
  li.innerHTML = `<p>${esc(text)}</p>`;
  $("#thread").appendChild(li);
}

function note(text, kind = "warn") {
  const li = document.createElement("li");
  li.className = "msg note";
  li.dataset.kind = kind;
  li.innerHTML = `<p>${esc(text)}</p>`;
  $("#thread").appendChild(li);
}

function addMessages(ms) {
  const th = $("#thread");
  let added = false;
  for (const m of ms) {
    if (CH.seen.has(m.id)) continue;
    CH.seen.add(m.id);
    CH.last = Math.max(CH.last, m.id);
    if (m.role === "user") th.querySelector(".msg.user.pending")?.remove();
    th.appendChild(msgEl(m));
    added = true;
  }
  if (added) {
    $("#starters").classList.toggle("few", CH.seen.size > 0);
    th.lastElementChild?.scrollIntoView({ block: "nearest" });
  }
}

async function send(text) {
  text = (text || "").trim();
  if (!text || CH.sending) return;
  CH.sending = true;
  $("#say").value = "";
  grow();
  $("#say-go").disabled = true;
  appendMine(text);
  const think = document.createElement("li");
  think.className = "msg assistant thinking";
  const slow = CH.status?.ai === "local";
  think.innerHTML = `<p>생각하는 중${slow ? " (인터넷이 없어 로컬 AI로 생각해서 조금 걸려요)" : ""}</p>`;
  $("#thread").appendChild(think);
  think.scrollIntoView({ block: "nearest" });
  try {
    const r = await api("/api/assist/chat", { method: "POST", body: JSON.stringify({ text }) });
    think.remove();
    addMessages(r.messages || []);
  } catch (e) {
    think.remove();
    note(`보내지 못했어요: ${e.message}`);
  } finally {
    CH.sending = false;
    $("#say-go").disabled = false;
    $("#say").focus();
    refreshAssist();
  }
}

// ---------------------------------------------------------------- 주기적으로
async function pollMessages() {
  try {
    const r = await api(`/api/assist/messages?after=${CH.last}`);
    addMessages(r.messages || []);
  } catch { /* 서버가 잠깐 바쁨 */ }
}

function pollSoon() { setTimeout(pollMessages, 400); setTimeout(refreshAssist, 900); }

async function refreshAssist() {
  try {
    const st = await api("/api/assist/status");
    CH.status = st;
    renderRooms(st.rooms || []);
    renderConn(st);
    renderTasks(st.tasks || []);
    renderSim(st);
  } catch { /* 다음에 다시 */ }
}

// ---------------------------------------------------------------- 개발 도구: 가상 캠퍼스
function renderSim(st) {
  const panel = $("#sim-panel");
  panel.hidden = !st.sim;
  if (!st.sim || !st.sim_state) return;
  const s = st.sim_state;
  const key = (s.places || []).join("|");
  if (CH.simPlaces !== key) {
    CH.simPlaces = key;
    $("#sim-here").innerHTML = (s.places || []).map((p) => `<option>${esc(p)}</option>`).join("") + `<option value="">학교 밖</option>`;
  }
  if (document.activeElement !== $("#sim-here")) $("#sim-here").value = s.here || "";
  $("#sim-zoom").checked = (s.apps || []).includes("Zoom");
  $("#sim-state").textContent = `가상 시각 ${String(s.now || "").slice(11, 16)}, 지금 공유기 ${s.cur ? "…" + s.cur.slice(-5).toUpperCase() : "없음"}${s.pinned ? " (고정)" : ""}`;
}

async function sim(body) {
  try { await api("/api/assist/sim", { method: "POST", body: JSON.stringify(body) }); } catch (e) { note(e.message); }
  refreshAssist();
}

function grow() {
  const t = $("#say");
  t.style.height = "auto";
  t.style.height = `${Math.min(t.scrollHeight, 192)}px`;
}

function initChat() {
  $("#tab-chat").addEventListener("click", () => showView("chat"));
  $("#tab-fix").addEventListener("click", () => showView("fix"));
  let v = "chat";
  try { v = localStorage.getItem("netdoc.view") || "chat"; } catch { /* 기본 */ }
  showView(v === "fix" ? "fix" : "chat");

  $("#composer").addEventListener("submit", (e) => { e.preventDefault(); send($("#say").value); });
  $("#say").addEventListener("input", grow);
  $("#say").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send($("#say").value); }
  });
  document.querySelectorAll("#starters [data-say]").forEach((b) => b.addEventListener("click", () => send(b.dataset.say)));
  $("#tt-start").addEventListener("click", () => {
    $("#say").placeholder = "시간표를 붙여 넣으세요. 예: 월 09:00-10:15 리눅스 아리관306호";
    $("#say").focus();
  });

  $("#room-add").addEventListener("click", () => {
    $("#room-form").hidden = false;
    $("#room-name").focus();
  });
  $("#room-cancel").addEventListener("click", () => { $("#room-form").hidden = true; $("#room-add").focus(); });
  $("#room-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = $("#room-name").value.trim();
    if (!name) { $("#room-name").focus(); return; }
    try {
      await api("/api/assist/rooms", { method: "POST", body: JSON.stringify({ name }) });
      $("#room-name").value = "";
      $("#room-form").hidden = true;
      refreshAssist();
    } catch (err) { note(err.message); }
  });

  $("#sim-here").addEventListener("change", () => sim({ move: true, here: $("#sim-here").value || null }));
  $("#sim-zoom").addEventListener("change", () => sim({ app: "Zoom", on: $("#sim-zoom").checked }));
  $("#sim-dl").addEventListener("change", () => sim({ download: Number($("#sim-dl").value) || 0 }));
  $("#sim-bad").addEventListener("click", () => { const cur = CH.status?.sim_state?.cur; if (cur) sim({ degrade: cur, loss: 0.6 }); });
  $("#sim-tick").addEventListener("click", async () => { try { await api("/api/assist/tick", { method: "POST" }); } catch { /* 무시 */ } pollSoon(); });

  pollMessages();
  refreshAssist();
  setInterval(pollMessages, 1500);
  setInterval(refreshAssist, 3000);
}

initChat();
