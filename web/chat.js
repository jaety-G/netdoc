// 넷닥 비서 화면: 왼쪽 대화(강의실 버튼, 진행 중인 작업, 대화), 오른쪽 실시간 연결 모니터. ($, esc, api, watch, S는 app.js)
const CH = { last: 0, sending: false, status: null, seen: new Set(), timer: null, simPlaces: "", live: null, evSeen: new Set() };
const SRC_KO = { gemini: "Gemini", local: "로컬 AI", rule: "규칙", ai: "AI" };
const NOTE_KINDS = new Set(["step", "warn", "done", "notify", "log", "release"]);
const DAY = "월화수목금토일";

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

// ---------------------------------------------------------------- 진행 중인 작업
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
  return `<p class="meta" data-src="${esc(d.source)}">${esc(s)}${sec}</p>`;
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
    $("#intro").hidden = true;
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
    renderTasks(st.tasks || []);
    $("#here").hidden = !st.here;
    $("#here").textContent = st.here ? `지금 ${st.here}` : "";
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
  $("#sim-state").textContent = `가상 시각 ${String(s.now || "").slice(11, 16)}, 공유기 ${s.cur ? "연결됨" : "없음"}${s.pinned ? " (고정)" : ""}`;
}

async function sim(body) {
  try { await api("/api/assist/sim", { method: "POST", body: JSON.stringify(body) }); } catch (e) { note(e.message); }
  refreshAssist();
}

// ---------------------------------------------------------------- 공유기 데이터 모으기 (assist/collect.py)
const COL = { running: false };

function renderCollect(v) {
  COL.running = v.running;
  $("#col-find").disabled = $("#col-fixed").disabled = v.running;
  $("#col-stop").disabled = !v.running || v.stopping;
  $("#col-place").disabled = v.running;
  if (v.running && document.activeElement !== $("#col-place")) $("#col-place").value = v.place;
  const what = v.fixed ? "상위 5개 쌓기" : "상위 5개 찾기";
  $("#col-state").textContent = v.running
    ? `${v.place}: ${what} 사이클 ${v.cycle}${v.stopping ? ", 멈추는 중 (지금 틱을 끝내고 고정을 풉니다)" : " 진행 중"}`
    : (v.cycle ? `${v.place}: ${what} ${v.cycle}사이클 하고 멈춤` : "");
  const log = $("#col-log");
  log.hidden = !v.lines.length;
  log.textContent = v.lines.slice(-14).join("\n");
  log.scrollTop = log.scrollHeight;
  const rows = v.ranking || [];
  $("#col-rank").hidden = !rows.length;
  $("#col-rows").innerHTML = rows.map((x, i) => `<tr${i < v.top ? ' class="col-top"' : ""}>
    <td>${i + 1}</td><td>${esc(x.bssid)}</td><td>${esc(x.band)} · ${esc(x.channel)}</td>
    <td class="num"><b>${x.score.toFixed(1)}</b></td><td class="num">${x.speed.toFixed(1)} Mbps</td>
    <td class="num">${Math.round(x.signal)}%</td><td class="num">${Math.round(x.keep * 100)}%</td><td class="num">${x.rows}줄</td></tr>`).join("");
}

async function refreshCollect() {
  if (!$("#collect").open && !COL.running) return;
  const place = $("#col-place").value.trim();
  try { renderCollect(await api(`/api/assist/collect?place=${encodeURIComponent(place)}`)); } catch { /* 다음에 다시 */ }
}

async function startCollect(fixed) {
  const place = $("#col-place").value.trim();
  if (!place) { $("#col-place").focus(); return; }
  try { localStorage.setItem("netdoc.colPlace", place); } catch { /* 저장 못 해도 됨 */ }
  try {
    renderCollect(await api("/api/assist/collect", { method: "POST", body: JSON.stringify({ place, fixed }) }));
  } catch (e) { note(e.message, "warn"); }
}

function initCollect() {
  try { $("#col-place").value = localStorage.getItem("netdoc.colPlace") || ""; } catch { /* 기본 */ }
  $("#col-find").addEventListener("click", () => startCollect(false));
  $("#col-fixed").addEventListener("click", () => startCollect(true));
  $("#col-stop").addEventListener("click", async () => {
    try { renderCollect(await api("/api/assist/collect/stop", { method: "POST" })); } catch (e) { note(e.message, "warn"); }
  });
  $("#col-place").addEventListener("change", refreshCollect);
  $("#collect").addEventListener("toggle", refreshCollect);
  setInterval(refreshCollect, 2000);
}

// ---------------------------------------------------------------- 오른쪽: 실시간 연결 모니터 (/api/assist/live)
const AI_BADGE = { gemini: ["Gemini로 대화", "ready"], ai: ["AI로 대화", "ready"], local: ["로컬 AI로 대화 (인터넷 없이)", "local"], rule: ["규칙으로 대화", "off"] };
const TW = 600, TH = 200;
const yOf = (ms) => TH - (Math.sqrt(Math.max(0, Math.min(ms ?? 0, 300))) / Math.sqrt(300)) * (TH - 8);   // 0~300ms, 낮은 쪽을 넓게
const num = (x, d = 0) => (x == null ? "-" : Number(x).toFixed(d));

function drawTrace(pts, events) {
  const svg = $("#trace");
  const fig = svg.parentElement;
  fig.querySelector(".trace-tags")?.remove();
  fig.querySelector(".trace-empty")?.remove();
  const n = Math.max(pts.length, 30);
  const xOf = (i) => (i / (n - 1)) * TW;
  let g = [10, 30, 100].map((ms) => `<line class="grid" x1="0" x2="${TW}" y1="${yOf(ms).toFixed(1)}" y2="${yOf(ms).toFixed(1)}"/>`).join("");
  // 끊긴 구간: 붉은 띠, 손실: 아래쪽 막대
  pts.forEach((p, i) => {
    const x = xOf(i), w = TW / (n - 1);
    if (!p.on) g += `<rect class="off" x="${(x - w / 2).toFixed(1)}" y="0" width="${w.toFixed(1)}" height="${TH}"/>`;
    else if (p.loss > 0) g += `<rect class="loss" x="${(x - 1.5).toFixed(1)}" y="${(TH - p.loss * 40).toFixed(1)}" width="3" height="${(p.loss * 40).toFixed(1)}"/>`;
  });
  // 응답 시간 선: 상태가 바뀌는 곳마다 색이 바뀌고, 끊긴 곳에서 끊김
  let seg = [], segState = null;
  const flush = () => { if (seg.length > 1) g += `<polyline class="line" data-s="${segState}" points="${seg.join(" ")}"/>`; };
  pts.forEach((p, i) => {
    if (!p.on || p.rtt == null) { flush(); seg = []; segState = null; return; }
    const pt = `${xOf(i).toFixed(1)},${yOf(p.rtt).toFixed(1)}`;
    if (segState && p.state !== segState) { seg.push(pt); flush(); seg = [pt]; }
    else seg.push(pt);
    segState = p.state;
  });
  flush();
  // 공유기가 바뀐 순간: 세로 점선 + 위쪽 꼬리표
  const tags = [];
  for (const e of events) {
    const i = pts.findIndex((p) => p.t >= e.t);
    if (i < 0) continue;
    const x = xOf(i);
    g += `<line class="mark" data-by="${esc(e.by || "")}" data-kind="${esc(e.kind)}" x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="0" y2="${TH}"/>`;
    const to = ((e.text.match(/→ (.+?)로 옮겼/) || [])[1] || "").replace(/ \(.+\)$/, "");
    const label = e.kind === "drop" ? "끊김" : `${e.by === "넷닥" ? "넷닥" : "Windows"} → ${to}`;
    tags.push(`<span data-by="${esc(e.by || "")}" data-kind="${esc(e.kind)}" style="left:${(x / TW * 100).toFixed(2)}%">${esc(label)}</span>`);
  }
  const last = pts[pts.length - 1];
  if (last?.on && last.rtt != null) {
    const x = xOf(pts.length - 1), y = yOf(last.rtt);
    g += `<rect class="now-dot" x="${(x - 3.5).toFixed(1)}" y="${(y - 3.5).toFixed(1)}" width="7" height="7"/>`;
  }
  svg.innerHTML = g;
  // 꼬리표가 겹치면 나중 것만 (점선은 모두 남김)
  const keep = tags.filter((t, i) => i === tags.length - 1 || parseFloat(tags[i + 1].match(/left:([\d.]+)%/)[1]) - parseFloat(t.match(/left:([\d.]+)%/)[1]) > 26);
  if (keep.length) fig.insertAdjacentHTML("beforeend", `<div class="trace-tags" aria-hidden="true">${keep.join("")}</div>`);
  if (!pts.length) fig.insertAdjacentHTML("beforeend", `<p class="trace-empty">처음 재는 중이에요</p>`);
}

function renderLive(v) {
  CH.live = v;
  const p = v.now || {};
  const st = v.moving ? "옮기는 중" : v.now ? p.state : "wait";      // 넷닥이 공유기를 바꾸는 동안은 재지 않음
  $("#vitals").dataset.state = st;
  $("#v-ap").textContent = !v.now ? "재는 중" : p.on ? p.ap : "와이파이 연결 안 됨";
  const meta = [];
  if (p.on && p.band) meta.push(esc(p.band));
  if (v.here) meta.push(esc(v.here));
  if (v.guarding) meta.push(`<span class="tag" data-on>넷닥이 지키는 중</span>`);
  else if (v.pinned) meta.push(`<span class="tag" data-on>이 공유기에 고정</span>`);
  $("#v-meta").innerHTML = meta.join(" · ");
  $("#v-state").textContent = st === "wait" ? "-" : st;
  $("#n-signal").textContent = num(p.signal);
  $("#n-rtt").textContent = num(p.rtt);
  $("#n-jitter").textContent = num(p.jitter);
  $("#n-loss").textContent = p.loss == null ? "-" : Math.round(p.loss * 100);
  const pts = (v.points || []).slice(-90);
  drawTrace(pts, (v.events || []).filter((e) => pts.length && e.t >= pts[0].t));
  const first = CH.evSeen.size === 0;
  $("#v-events").innerHTML = (v.events || []).slice(-6).reverse().map((e) => {
    const key = `${e.t}|${e.text}`;
    const fresh = !first && !CH.evSeen.has(key);
    CH.evSeen.add(key);
    return `<li class="${fresh ? "fresh" : ""}" data-by="${esc(e.by || "")}" data-kind="${esc(e.kind)}"><time>${esc(e.t)}</time><span>${esc(e.text)}</span></li>`;
  }).join("");
  const [label, state] = AI_BADGE[v.ai] || AI_BADGE.rule;
  $("#ai").dataset.state = state;
  $("#ai-text").textContent = label;
  $("#v-brain").innerHTML = v.ai === "local" ? "<b>인터넷이 없어도</b> 이 노트북 안의 AI가 알아듣고, 규칙과 학습 기록으로 고쳐요."
    : v.ai === "rule" ? "AI 없이 <b>규칙과 학습 기록</b>으로 움직여요. 흔한 부탁은 알아들어요."
    : "대화는 Gemini가 알아듣고, <b>연결을 바꾸는 판단은 이 노트북 안에서</b> 규칙과 학습 기록으로 해요.";
  const fj = v.fix_job;
  if (fj && fj.id && (!S || S.job !== fj.id)) watch(fj.id, fj.kind || "A");
}

async function pollLive() {
  try { renderLive(await api("/api/assist/live")); } catch { /* 서버가 잠깐 바쁨 */ }
}

function grow() {
  const t = $("#say");
  t.style.height = "auto";
  t.style.height = `${Math.min(t.scrollHeight, 192)}px`;
}

function initChat() {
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

  initCollect();
  pollMessages();
  refreshAssist();
  setInterval(pollMessages, 1500);
  setInterval(refreshAssist, 3000);
  pollLive();
  setInterval(pollLive, 2000);
}

initChat();
