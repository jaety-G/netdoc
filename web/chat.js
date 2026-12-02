// 넷닥 비서 화면: 왼쪽 대화(강의실 버튼, 진행 중인 작업, 대화), 오른쪽 실시간 연결 모니터. ($, esc, api, watch, S는 app.js)
const CH = { last: 0, sending: false, status: null, seen: new Set(), timer: null, simPlaces: "", live: null, evSeen: new Set(),
             off: 0, vel: 0, allPts: [], allEv: [], waiting: false };   // off: 그래프를 지난 쪽으로 끈 점 수 (0 = 지금)
const SRC_KO = { gemini: "Gemini", local: "로컬 AI", rule: "규칙", ai: "AI" };
const NOTE_KINDS = new Set(["step", "warn", "done", "notify", "log", "release"]);

// ---------------------------------------------------------------- 강의실
function modalErr(sel, msg) {
  const el = $(sel);
  if (!el) return;
  el.textContent = msg || "";
  el.hidden = !msg;
}

function renderRooms(rooms) {
  const box = $("#rooms");
  const add = $("#room-add");
  const existing = new Map();
  box.querySelectorAll("button.room[data-id]").forEach((b) => existing.set(b.dataset.id, b));
  const keep = new Set();
  for (const r of rooms) {
    const key = String(r.id);
    keep.add(key);
    let b = existing.get(key);
    if (!b) {
      b = document.createElement("button");
      b.type = "button";
      b.className = "room";
      b.dataset.id = key;
      b.addEventListener("click", () => { if (!b.dataset.held) pressRoom(b._room, b); delete b.dataset.held; });
      b.addEventListener("contextmenu", (e) => { e.preventDefault(); editRoom(b._room); });   // 오른쪽 클릭: 이름 바꾸기·지우기
      let hold;                                                                               // 길게 누르기 (터치)
      b.addEventListener("pointerdown", () => { hold = setTimeout(() => { b.dataset.held = "1"; editRoom(b._room); }, 600); });
      ["pointerup", "pointerleave", "pointercancel"].forEach((ev) => b.addEventListener(ev, () => clearTimeout(hold)));
    }
    b._room = r;
    const title = `${r.name}에서 가장 알맞은 공유기에 연결`;
    if (b.title !== title) b.title = title;
    const cur = String(!!r.here);
    if (b.getAttribute("aria-current") !== cur) b.setAttribute("aria-current", cur);
    if (b.textContent !== r.name) b.textContent = r.name;
    box.insertBefore(b, add);
  }
  for (const [key, b] of existing) {
    if (!keep.has(key)) b.remove();
  }
}

// 강의실 이름 바꾸기·지우기 (11/30)
function editRoom(r) {
  const dlg = $("#room-edit");
  dlg.dataset.id = r.id;
  dlg.dataset.name = r.name;
  $("#room-edit-title").textContent = `${r.name} 고치기`;
  $("#room-edit-name").value = r.name;
  modalErr("#room-edit-err", "");
  dlg.showModal();
  $("#room-edit-name").select();
}

async function pressRoom(r, b) {
  b.disabled = true;
  try {
    await api(`/api/assist/rooms/${r.id}/connect`, { method: "POST", body: JSON.stringify({ goal: "stable" }) });
    pollSoon();
  } catch (e) { note(e.message, "warn"); }
  setTimeout(() => { b.disabled = false; }, 2500);
}

// ---------------------------------------------------------------- 시작할 때 장소 고르기 (11/30: 예전 장소를 그대로 쓰면 기록이 섞임)
async function askWhere() {
  const dlg = $("#where");
  let rooms = [];
  try {
    if (!(await api("/api/assist/status")).need_place) return;     // 넷닥을 켠 뒤 처음만 (새로 고침에는 다시 묻지 않음)
    rooms = (await api("/api/assist/rooms")).rooms || [];
  } catch { setTimeout(askWhere, 1500); return; }
  const box = $("#where-rooms");
  box.innerHTML = "";
  for (const r of rooms) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "room";
    b.textContent = r.name;
    b.addEventListener("click", () => pickHere(r.id));
    box.append(b);
  }
  modalErr("#where-err", "");
  dlg.showModal();
  (box.querySelector("button") || $("#where-name")).focus();
}

async function pickHere(id) {
  modalErr("#where-err", "");
  try {
    await api("/api/assist/here", { method: "POST", body: JSON.stringify({ room_id: id }) });
    $("#where").close();
    refreshAssist();
  } catch (e) {
    modalErr("#where-err", e.message);
  }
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
  return `<p class="meta" data-src="${esc(d.source)}">${esc(s)}</p>`;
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
      const mine = appendMine(b.dataset.q);
      try { await api("/api/assist/confirm", { method: "POST", body: JSON.stringify({ id: d.confirm, yes }) }); }
      catch (e) { mine.remove(); note(e.message, "warn"); }      // 이미 처리된 확인: 고른 말풍선을 남기지 않음 (11/27 화면 시험)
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
  li.dataset.text = text.slice(0, 500);      // 서버에서 같은 말이 오면 이 자리를 바꿈 (11/27: 다른 말 자리를 바꾸던 문제)
  li.innerHTML = `<p>${esc(text)}</p>`;
  $("#thread").appendChild(li);
  return li;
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
    const el = msgEl(m);
    const mine = m.role === "user" && [...th.querySelectorAll(".msg.user.pending")].find((x) => x.dataset.text === m.text);
    if (mine) mine.replaceWith(el);          // 서버에서 온 내 말은 화면에 먼저 띄운 자리 그대로
    else th.appendChild(el);
    added = true;
  }
  const think = th.querySelector(".msg.thinking");
  if (think) th.appendChild(think);          // '생각하는 중'은 늘 맨 아래 (내 말 위로 올라가지 않게)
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
  CH.ctrl = new AbortController();
  goButton("stop");
  const mine = appendMine(text);
  const think = document.createElement("li");
  think.className = "msg assistant thinking";
  const slow = CH.status?.ai === "local";
  think.innerHTML = `<p>생각하는 중${slow ? " (인터넷이 없어 로컬 AI로 생각해서 조금 걸려요)" : ""}</p>`;
  $("#thread").appendChild(think);
  think.scrollIntoView({ block: "nearest" });
  try {
    const r = await api("/api/assist/chat", { method: "POST", body: JSON.stringify({ text }), signal: CH.ctrl.signal });
    think.remove();
    addMessages(r.messages || []);
  } catch (e) {
    think.remove();
    if (e.name !== "AbortError") { mine.classList.remove("pending"); note(`보내지 못했어요: ${e.message}`); }   // 멈춤은 서버의 '멈췄어요.'가 대신
  } finally {
    CH.sending = false;
    CH.ctrl = null;
    goButton("send");
    $("#say").focus();
    refreshAssist();
  }
}

// 보내기 버튼 = 생각하는 동안 멈추기 버튼 (네모)
function goButton(mode) {
  const b = $("#say-go");
  b.dataset.mode = mode;
  b.disabled = false;
  b.title = mode === "stop" ? "멈추기" : "보내기";
  b.querySelector("use").setAttribute("href", mode === "stop" ? "#i-stop" : "#i-send");
  b.querySelector(".lbl").textContent = b.title;
}

function stopChat() {
  if (!CH.ctrl) return;
  CH.ctrl.abort();                       // 화면은 바로 멈춤
  api("/api/assist/chat/stop", { method: "POST" }).catch(() => {}).finally(pollSoon);   // 서버는 늦게 온 답을 버림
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
  $("#col-place").disabled = $("#col-cycles").disabled = v.running;
  if (v.running && document.activeElement !== $("#col-cycles")) $("#col-cycles").value = v.cycles || 0;
  if (v.running && document.activeElement !== $("#col-place")) $("#col-place").value = v.place;
  const what = v.fixed ? "상위 5개 쌓기" : "상위 5개 찾기";
  $("#col-state").textContent = v.running
    ? `${v.place}: ${what} 사이클 ${v.cycle}${v.cycles ? `/${v.cycles}` : ""}${v.stopping ? ", 멈추는 중 (지금 틱을 끝내고 고정을 풉니다)" : " 진행 중"}`
    : (v.cycle ? `${v.place}: ${what} ${v.cycle}사이클 하고 멈춤` : "");
  const log = $("#col-log");
  log.hidden = !v.lines.length;
  log.textContent = v.lines.slice(-14).join("\n");
  log.scrollTop = log.scrollHeight;
  const rows = v.ranking || [];
  $("#col-rank").hidden = !rows.length;
  $("#col-rows").innerHTML = rows.map((x, i) => `<tr${i < v.top && x.eligible ? ' class="col-top"' : ""}>
    <td>${i + 1}</td><td>${esc(x.bssid)}</td><td>${esc(x.band)} · ${esc(x.channel)}</td>
    <td class="num"><b>${x.score.toFixed(1)}</b></td><td class="num">${x.speed.toFixed(1)} Mbps</td><td class="num">${Math.round(x.stable)}${x.stable_from === "ping" ? "" : " (신호)"}</td>
    <td class="num">${Math.round(x.signal)}%</td><td class="num">${Math.round(x.keep * 100)}%</td><td class="num">${x.trials}시행 ${x.rows}줄${x.eligible ? "" : " (기준 미달)"}</td></tr>`).join("");
}

async function refreshCollect() {
  if (!$("#collect").open && !COL.running) return;
  const place = $("#col-place").value.trim();
  try { renderCollect(await api(`/api/assist/collect?place=${encodeURIComponent(place)}`)); } catch { /* 다음에 다시 */ }
}

async function startCollect(fixed) {
  const place = $("#col-place").value.trim();
  if (!place) { $("#col-place").focus(); return; }
  const cycles = Math.max(0, Math.min(100, Math.round(Number($("#col-cycles").value) || 0)));
  $("#col-cycles").value = cycles;
  try { localStorage.setItem("netdoc.colPlace", place); localStorage.setItem("netdoc.colCycles", String(cycles)); } catch { /* 저장 못 해도 됨 */ }
  try {
    renderCollect(await api("/api/assist/collect", { method: "POST", body: JSON.stringify({ place, fixed, cycles }) }));
  } catch (e) { note(e.message, "warn"); }
}

function initCollect() {
  try {
    $("#col-place").value = localStorage.getItem("netdoc.colPlace") || "";
    $("#col-cycles").value = localStorage.getItem("netdoc.colCycles") || "0";
  } catch { /* 기본 */ }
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
// 지금 누가 알아듣는지 (11/26 문구): API = Gemini(인터넷 됨), 로컬 AI = 이 노트북의 Gemma(인터넷 없음)
const AI_BADGE = { gemini: ["API (인터넷 O)", "ready"], ai: ["API (인터넷 O)", "ready"], local: ["로컬 AI (인터넷 X)", "local"], rule: ["규칙 (AI 없음)", "off"] };
const TW = 600, TH = 200;
const yOf = (ms) => TH - (Math.sqrt(Math.max(0, Math.min(ms ?? 0, 300))) / Math.sqrt(300)) * (TH - 8);   // 0~300ms, 낮은 쪽을 넓게
const num = (x, d = 0) => (x == null ? "-" : Number(x).toFixed(d));

function drawTrace(pts, events, waiting = false, live = true) {
  const svg = $("#trace");
  const fig = svg.parentElement;
  fig.querySelector(".trace-tags")?.remove();
  fig.querySelector(".trace-empty")?.remove();
  fig.querySelector(".trace-time")?.remove();
  const n = Math.max(pts.length, 30);
  const xOf = (i) => (i / (n - 1)) * TW;
  // 선 아래 빛 채움(.area)과 아래쪽 잔눈금(.tick): 테마가 켤 때만 보임 (theme-*.css, 11/26)
  let g = `<defs><linearGradient id="trace-fill" x1="0" y1="0" x2="0" y2="1"><stop offset="0" class="tf-top"/><stop offset="1" class="tf-bot"/></linearGradient></defs>`;
  g += [10, 30, 100].map((ms) => `<line class="grid" x1="0" x2="${TW}" y1="${yOf(ms).toFixed(1)}" y2="${yOf(ms).toFixed(1)}"/>`).join("");
  for (let i = 0; i < n; i += 5) g += `<line class="tick" x1="${xOf(i).toFixed(1)}" x2="${xOf(i).toFixed(1)}" y1="${TH - (i % 15 ? 3 : 7)}" y2="${TH}"/>`;
  let run = [];
  const area = () => { if (run.length > 1) g += `<polygon class="area" points="${run.join(" ")} ${run[run.length - 1].split(",")[0]},${TH} ${run[0].split(",")[0]},${TH}"/>`; run = []; };
  pts.forEach((p, i) => { if (!p.on || p.rtt == null) area(); else run.push(`${xOf(i).toFixed(1)},${yOf(p.rtt).toFixed(1)}`); });
  area();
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
    const to = String(e.to || (e.text.match(/→ (.+?)로 옮겼/) || [])[1] || (e.text.match(/^(.+?)에 다시 붙었/) || [])[1] || "공유기").replace(/ \(.+\)$/, "");
    const label = e.kind === "guard_start" ? "연결 유지 시작" : e.kind === "guard_end" ? "연결 유지 끝" : e.kind === "drop" ? "끊김" : `${e.by === "넷닥" ? "넷닥이" : "Windows가"} ${to}${/[가-힣]$/.test(to) && (to.charCodeAt(to.length - 1) - 0xac00) % 28 && (to.charCodeAt(to.length - 1) - 0xac00) % 28 !== 8 ? "으로" : "로"} 옮김`;
    const pct = x / TW * 100;   // 가장자리 표시는 안쪽으로 붙여서 오른쪽 눈금 글자를 덮지 않게 (11/27 화면 시험)
    // 연결 유지 시작 꼬리표는 점선 왼쪽, 끝 꼬리표는 오른쪽에 붙여 둘이 가까워도 안 겹치게 (가장자리면 안쪽으로)
    const align = e.kind === "guard_start" ? (pct < 20 ? "start" : "end") : e.kind === "guard_end" ? (pct > 80 ? "end" : "start")
      : pct > 75 ? "end" : pct < 25 ? "start" : "mid";
    tags.push(`<span data-by="${esc(e.by || "")}" data-kind="${esc(e.kind)}" data-align="${align}" style="left:${pct.toFixed(2)}%">${esc(label)}</span>`);
  }
  const last = pts[pts.length - 1];
  if (live && last?.on && last.rtt != null) {
    const x = xOf(pts.length - 1), y = yOf(last.rtt);
    g += `<rect class="now-dot" x="${(x - 3.5).toFixed(1)}" y="${(y - 3.5).toFixed(1)}" width="7" height="7"/>`;
  }
  svg.innerHTML = g;
  // y축 숫자는 격자선과 같은 높이에 (11/30: 전에는 높이를 똑같이 나눠 놓아 선과 어긋남)
  const axis = fig.querySelector(".trace-axis");
  if (axis && !axis.dataset.placed) {
    axis.innerHTML = [300, 100, 30, 10, 0].map((ms) => `<span style="top:${(yOf(ms) / TH * 100).toFixed(1)}%">${ms === 300 ? "300ms" : ms}</span>`).join("");
    axis.dataset.placed = "1";
  }
  // 꼬리표가 겹치면 나중 것만 (점선은 모두 남김)
  // 같은 줄(위: 공유기 바뀜·끊김, 아래: 연결 유지 시작·끝)끼리만 겹침을 봄
  const row = (t) => (t.includes('data-kind="guard') ? 1 : 0);
  const pos = (t) => parseFloat(t.match(/left:([\d.]+)%/)[1]);
  const keep = tags.filter((t, i) => { const nxt = tags.slice(i + 1).find((u) => row(u) === row(t)); return row(t) === 1 || !nxt || pos(nxt) - pos(t) > 26; });
  if (keep.length) fig.insertAdjacentHTML("beforeend", `<div class="trace-tags" aria-hidden="true">${keep.join("")}</div>`);
  if (!pts.length) fig.insertAdjacentHTML("beforeend", `<p class="trace-empty">${waiting ? "장소를 고르면 시작해요" : "처음 재는 중이에요"}</p>`);
  else fig.insertAdjacentHTML("beforeend", `<p class="trace-time" aria-hidden="true"><span>${esc(pts[0].t.slice(0, 5))}</span><span>${live ? "지금" : esc(last.t.slice(0, 5))}</span></p>`);
  fig.querySelector(".trace-now").hidden = live;
}

function renderLive(v) {
  CH.live = v;
  const p = v.now || {};
  const st = v.moving ? "옮기는 중" : v.now ? p.state : "wait";      // 넷닥이 공유기를 바꾸는 동안은 재지 않음
  $("#vitals").dataset.state = st;
  // 연결 상태 한 마디 (11/26): 연결됨 / 연결 중(처음 재는 중이거나 넷닥이 옮기는 중) / 연결 안 됨
  $("#v-label").textContent = v.moving || !v.now ? "연결 중" : p.on ? "연결됨" : "연결 안 됨";
  // 큰 글씨는 장소, 그 아래 작은 글씨는 공유기와 대역 (11/30). 장소를 안 골랐으면 큰 글씨가 공유기
  const apLine = p.on ? [p.ap, p.band].filter(Boolean).join(" ") : "와이파이 없음";
  $("#v-ap").textContent = v.need_place ? "기다리는 중" : !v.now ? "재는 중" : v.here || (p.on ? p.ap : "와이파이 없음");
  const meta = [];
  if (v.now && v.here) meta.push(esc(apLine));
  else if (p.on && p.band) meta.push(esc(p.band));
  if (v.guarding) meta.push(`<span class="tag" data-on>넷닥이 연결 유지 중</span>`);
  else if (v.pinned) meta.push(`<span class="tag" data-on>이 공유기에 고정</span>`);
  $("#v-meta").innerHTML = meta.join(" ");
  $("#v-state").textContent = st === "wait" ? "-" : st;
  $("#n-signal").textContent = num(p.signal);
  $("#n-rtt").textContent = num(p.rtt);
  $("#n-jitter").textContent = num(p.jitter);
  $("#n-loss").textContent = p.loss == null ? "-" : Math.round(p.loss * 100);
  // 숫자마다 좋음·보통·나쁨 (11/30). 기준은 assist/quality.py와 같음, 신호는 검사 C02 기준(70%·40%)
  const lvl = (id, v, good, bad, low = false) => {
    const el = $(id);
    if (v == null || !p.on) { el.hidden = true; return; }
    const s = low ? (v >= good ? "좋음" : v >= bad ? "보통" : "나쁨") : (v <= good ? "좋음" : v < bad ? "보통" : "나쁨");
    el.hidden = false; el.textContent = s; el.dataset.s = s;
  };
  lvl("#l-signal", p.signal, 70, 40, true);
  lvl("#l-rtt", p.rtt, 15, 50);
  lvl("#l-jitter", p.jitter, 25, 70);
  lvl("#l-loss", p.loss, 0, 0.2);
  const all = v.points || [];
  if (CH.off > 0 && all.length > CH.allPts.length) CH.off += all.length - CH.allPts.length;   // 지난 쪽을 보는 중이면 화면을 그 자리에 둠
  CH.allPts = all; CH.allEv = v.events || []; CH.waiting = !!v.need_place;
  drawView();
  const first = CH.evSeen.size === 0;
  $("#v-events").innerHTML = (v.events || []).slice(-6).reverse().map((e) => {
    const key = `${e.t}|${e.text}`;
    const fresh = !first && !CH.evSeen.has(key);
    CH.evSeen.add(key);
    return `<li class="${fresh ? "fresh" : ""}" data-by="${esc(e.by || "")}" data-kind="${esc(e.kind)}"><time>${esc(e.t)}</time><span>${esc(e.text)}</span></li>`;
  }).join("");
  if (CH.aiPicking) return;               // 고른 직후 잠깐은 예전 상태로 덮지 않게
  const [label, state] = AI_BADGE[v.ai] || AI_BADGE.rule;
  $("#ai").dataset.state = state;
  $("#ai-text").textContent = state === "off" && v.ai_why ? `규칙 (${v.ai_why})` : label;   // Gemini를 못 쓰는 이유 (11/27)
  const fj = v.fix_job;
  if (fj && fj.id && (!S || S.job !== fj.id)) watch(fj.id, fj.kind || "A");
}

// 머리줄 알약: 해·달 버튼처럼 누르면 API ↔ 로컬 AI (외부 AI 켜기·끄기 설정을 그대로 씀, 키는 화면에 오지 않음)
async function toggleAi() {
  let s = {};
  try { s = await api("/api/ai/settings"); } catch { /* 못 읽으면 지금 표시대로 */ }
  const nowApi = s.external !== false && !!s.has_key;
  if (!nowApi && (!s.has_key || s.unsupported)) {
    note("Gemini 키가 없어서 API로 바꿀 수 없어요. 아래 개발 도구에서 키를 넣으면 바꿀 수 있어요.");
    return;
  }
  pickAi(!nowApi);
}

async function pickAi(external) {
  const [label, state] = external ? AI_BADGE.gemini : AI_BADGE.local;
  $("#ai").dataset.state = state;
  $("#ai-text").textContent = label;
  CH.aiPicking = true;
  try {
    await api("/api/ai/settings", { method: "POST", body: JSON.stringify({ external }) });
  } catch (e) {
    note(`AI를 바꾸지 못했어요: ${e.message}`);
  } finally {
    CH.aiPicking = false;
    refreshAssist();
    pollLive();
  }
}

// ---------------------------------------------------------------- 그래프 좌우로 끌기 (11/30): 지난 30분까지
const VIEW = 90;                         // 한 화면 = 점 90개 (3분)
function drawView() {
  const all = CH.allPts;
  CH.off = Math.max(0, Math.min(CH.off, Math.max(0, all.length - VIEW)));
  const end = all.length - Math.round(CH.off);
  const pts = all.slice(Math.max(0, end - VIEW), end);
  const ev = CH.allEv.filter((e) => pts.length && e.t >= pts[0].t && e.t <= pts[pts.length - 1].t);
  drawTrace(pts, ev, CH.waiting, Math.round(CH.off) === 0);
}

function initTraceDrag() {
  const fig = $("#trace").parentElement;
  let x0 = null, last = 0, t0 = 0, raf = 0;
  const per = () => VIEW / Math.max(1, $("#trace").getBoundingClientRect().width);   // 화면 1px = 점 몇 개
  // 애니메이션은 setTimeout으로 (requestAnimationFrame은 창이 가려지면 멈춤)
  const glide = () => {                  // 손을 떼면 미끄러지듯 멈춤
    clearTimeout(raf);
    const step = () => {
      CH.vel *= 0.92;
      if (Math.abs(CH.vel) < 0.02) return;
      CH.off += CH.vel; drawView(); raf = setTimeout(step, 16);
    };
    raf = setTimeout(step, 16);
  };
  fig.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || e.target.closest(".trace-now")) return;
    clearTimeout(raf); x0 = last = e.clientX; t0 = performance.now(); CH.vel = 0;
    fig.setPointerCapture(e.pointerId); fig.dataset.drag = "1";
  });
  fig.addEventListener("pointermove", (e) => {
    if (x0 == null) return;
    const dx = e.clientX - last, now = performance.now();
    CH.vel = dx * per() / Math.max(1, now - t0) * 16;      // 점/프레임
    CH.off += dx * per(); last = e.clientX; t0 = now; drawView();
  });
  const up = () => { if (x0 == null) return; x0 = null; delete fig.dataset.drag; glide(); };
  fig.addEventListener("pointerup", up);
  fig.addEventListener("pointercancel", up);
  fig.addEventListener("wheel", (e) => {   // 노트북 터치패드 좌우 밀기, Shift+휠
    const d = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.shiftKey ? e.deltaY : 0;
    if (!d) return;
    e.preventDefault(); clearTimeout(raf);
    CH.off -= d * per(); drawView();
  }, { passive: false });
  fig.querySelector(".trace-now").addEventListener("click", () => {
    clearTimeout(raf);
    const step = () => { CH.off *= 0.8; if (CH.off < 0.5) CH.off = 0; drawView(); if (CH.off) raf = setTimeout(step, 16); };
    raf = setTimeout(step, 16);
  });
  fig.addEventListener("dblclick", () => fig.querySelector(".trace-now").click());
}

async function pollLive() {
  try { renderLive(await api("/api/assist/live")); } catch { /* 서버가 잠깐 바쁨 */ }
}

function grow() {
  const t = $("#say");
  t.style.height = "auto";
  t.style.height = `${Math.min(t.scrollHeight, 192)}px`;
}

// ---------------------------------------------------------------- 밝은 화면(Dusk) / 어두운 화면(Ribbon)
function setMode(m) {
  document.documentElement.dataset.mode = m;
  $("#theme-light").media = m === "light" ? "all" : "not all";
  $("#theme-dark").media = m === "dark" ? "all" : "not all";
  const next = m === "light" ? "어두운 화면으로" : "밝은 화면으로";
  $("#mode-toggle").title = next;
  $("#mode-toggle").setAttribute("aria-label", next);
  try { localStorage.setItem("netdoc.mode", m); } catch { /* 저장 못 해도 이번에는 바뀜 */ }
}

function initChat() {
  setMode(document.documentElement.dataset.mode === "dark" ? "dark" : "light");
  $("#mode-toggle").addEventListener("click", () => setMode(document.documentElement.dataset.mode === "dark" ? "light" : "dark"));
  $("#ai").addEventListener("click", toggleAi);
  $("#composer").addEventListener("submit", (e) => { e.preventDefault(); if (CH.sending) stopChat(); else send($("#say").value); });
  $("#say").addEventListener("input", grow);
  $("#say").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send($("#say").value); }
  });
  document.querySelectorAll("#starters [data-say]").forEach((b) => b.addEventListener("click", () => send(b.dataset.say)));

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
  $("#sim-reset").addEventListener("click", async () => {
    if (!confirm("가상 캠퍼스 시연 기록과 강의실 목록을 모두 초기화할까요?")) return;
    try {
      await api("/api/assist/sim/reset", { method: "POST" });
      CH.last = 0; CH.seen.clear(); CH.allPts = []; CH.allEv = []; CH.evSeen.clear(); CH.off = 0;
      $("#thread").innerHTML = "";
      $("#intro").hidden = false;
      refreshAssist(); pollLive();
      note("데모를 초기화했어요.");
    } catch (err) { note(err.message, "warn"); }
  });
  $("#clear-history").addEventListener("click", async () => {
    if (!confirm("대화·측정·사건 기록을 지울까요? 강의실과 배운 공유기 학습 기록은 그대로 남아요.")) return;
    try {
      await api("/api/assist/history/clear", { method: "POST" });
      CH.last = 0; CH.seen.clear(); CH.allPts = []; CH.allEv = []; CH.evSeen.clear(); CH.off = 0;
      $("#thread").innerHTML = "";
      $("#intro").hidden = false;
      refreshAssist(); pollLive();
      note("대화·측정 기록을 지웠어요.");
    } catch (err) { note(err.message, "warn"); }
  });

  $("#where-none").addEventListener("click", () => pickHere(null));
  $("#room-edit-close").addEventListener("click", () => $("#room-edit").close());
  $("#room-edit-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    modalErr("#room-edit-err", "");
    const id = $("#room-edit").dataset.id, name = $("#room-edit-name").value.trim();
    if (!name) { $("#room-edit-name").focus(); return; }
    try { await api(`/api/assist/rooms/${id}`, { method: "PATCH", body: JSON.stringify({ name }) }); $("#room-edit").close(); refreshAssist(); }
    catch (err) { modalErr("#room-edit-err", err.message); }
  });
  $("#room-edit-delete").addEventListener("click", async () => {
    modalErr("#room-edit-err", "");
    const id = $("#room-edit").dataset.id, name = $("#room-edit").dataset.name;
    if (!confirm(`${name}을(를) 지울까요? 이 강의실에서 배운 공유기 기록도 함께 지워지고 되돌릴 수 없어요.`)) return;
    try { await api(`/api/assist/rooms/${id}`, { method: "DELETE" }); $("#room-edit").close(); refreshAssist(); }
    catch (err) { modalErr("#room-edit-err", err.message); }
  });
  $("#where").addEventListener("cancel", (e) => e.preventDefault());   // Esc로 닫지 않음: 장소를 꼭 고름
  $("#where-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    modalErr("#where-err", "");
    const name = $("#where-name").value.trim();
    if (!name) { $("#where-name").focus(); return; }
    try {
      const r = await api("/api/assist/rooms", { method: "POST", body: JSON.stringify({ name }) });
      $("#where-name").value = "";
      pickHere(r.id);
    } catch (err) { modalErr("#where-err", err.message); }
  });

  askWhere();
  initCollect();
  initTraceDrag();
  pollMessages();
  refreshAssist();
  pollLive();
  // 비활성 탭(최소화·다른 탭)에서는 폴링을 건너뛰어 CPU·배터리·와이파이 측정 부하를 줄이고, 돌아오면 즉시 갱신
  setInterval(() => { if (!document.hidden) pollMessages(); }, 1500);
  setInterval(() => { if (!document.hidden) refreshAssist(); }, 3000);
  setInterval(() => { if (!document.hidden) pollLive(); }, 2000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) { pollMessages(); refreshAssist(); pollLive(); }
  });
}

initChat();
