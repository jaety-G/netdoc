// 실사용 시험 (화면 쪽, 11/27): 학교 가상 캠퍼스를 띄우고 자동 사용자가 화면을 마구 써 보며 화면 문제를 모은다.
//   node tests/explore.mjs [걸음 수=80] [씨앗=1]      (준비: npm install, Edge 또는 Chrome)
// Gemini는 eval/tape/ 기록을 재생(없으면 진짜 Gemini, 키는 이 폴더 ai_settings.json을 임시 폴더로 복사, 출력 안 함)
// 하는 일: 채팅(Enter / 보내기 버튼), 답 버튼 누르기, 생각 중 멈추기, 해·달, AI 알약, 강의실 버튼·추가, 창 크기, 새로고침,
//          가상 캠퍼스 사고(와이파이 끄기, 강의실 이동, 공유기 망가뜨리기)
// 자동 검사: 화면 JS 오류, 실패한 요청(5xx), 보낸 말과 화면의 내 말풍선 수가 다름, 대기 표시가 남은 내 말, '생각하는 중'이 오래 남음,
//            버튼이 멈추기 모양으로 남음, 가로 넘침. 결과와 스크린샷: eval/results/explore_<시각>/
import { spawn } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import puppeteer from "puppeteer-core";

const STEPS = Number(process.argv[2] || 80);
let seed = Number(process.argv[3] || 1);
const rnd = () => { seed = (seed * 16807) % 2147483647; return (seed - 1) / 2147483646; };
const pick = (a) => a[Math.floor(rnd() * a.length)];
const PORT = 8798;
const URL = `http://127.0.0.1:${PORT}/`;
const ROOT = process.cwd();
const BROWSERS = [process.env.NETDOC_BROWSER, "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe", "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"].filter(Boolean);
const SAY = ["1시간 동안 절대 안 끊기게 해 줘", "연결해 빨리", "지금 연결 어때?", "아까 왜 끊겼어?", "빠른 와이파이로 바꿔 줘",
  "인터넷이 안 돼", "취소해", "고정 풀어 줘", "ㅇㅇ", "?", "와파 안됨", "오늘 날씨 어때?", "607호 가장 좋은 공유기로",
  "실수로 와이파이 껐어 다시 켜 줘", "줌 켜지면 알아서 안정적으로 해 줘", "🙂", "회의가 있는데 ".repeat(40) + "안 끊기게"];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const stamp = new Date().toISOString().replace(/[-:T]/g, "").slice(0, 14);
const OUT = join(ROOT, "eval", "results", `explore_${stamp}`);

// 넷닥을 켜면 먼저 뜨는 '지금 어디 계세요?' 창 (11/30): 강의실이 있으면 첫 강의실, 없으면 '모르겠어요'
async function pickPlace(page) {
  const open = await page.waitForFunction(() => document.querySelector("#where")?.open, { timeout: 10000 }).then(() => true, () => false);
  if (!open) return false;
  await new Promise((r) => setTimeout(r, 300));
  const room = await page.$("#where-rooms .room");
  await (room || await page.$("#where-none")).click();
  await page.waitForFunction(() => !document.querySelector("#where").open, { timeout: 10000 });
  return true;
}

async function main() {
  const exe = BROWSERS.find((p) => existsSync(p));
  if (!exe) { console.log("Edge나 Chrome을 찾지 못했어요"); process.exit(2); }
  mkdirSync(OUT, { recursive: true });
  const data = mkdtempSync(join(tmpdir(), "netdoc-explore-"));
  for (const f of [join(ROOT, "ai_settings.json"), join(ROOT, "dist", "NetDoc_data", "ai_settings.json")]) {   // 키가 있는 설정 (출력 안 함)
    try { if (existsSync(f) && JSON.parse(readFileSync(f, "utf8")).gemini_key) { copyFileSync(f, join(data, "ai_settings.json")); break; } } catch { /* 다음 */ }
  }
  const server = spawn("python", ["launcher.py", "--sim", "--no-browser", "--port", String(PORT)], {
    env: { ...process.env, NETDOC_DATA: data, PYTHONIOENCODING: "utf-8", NETDOC_AI_TAPE: join(ROOT, "eval", "tape") }, stdio: "ignore" });
  const probs = [];
  const log = [];
  const problem = (what, detail = "") => { probs.push({ step: log.length, what, detail: String(detail).slice(0, 300) }); console.log(`문제: ${what} ${detail}`.slice(0, 200)); };
  let browser;
  let sent = 0;
  try {
    for (let i = 0; i < 60; i++) { try { if ((await fetch(URL)).ok) break; } catch { /* 아직 */ } await sleep(500); }
    const api = (p, b) => fetch(URL.slice(0, -1) + p, { method: b ? "POST" : "GET", headers: { "Content-Type": "application/json", "X-NetDoc": "1" }, body: b ? JSON.stringify(b) : undefined }).then((r) => r.json()).catch(() => ({}));
    for (const n of ["아리관301호", "아리관306호", "아리관607호"]) await api("/api/assist/rooms", { name: n });
    await api("/api/assist/sim", { move: true, here: "아리관306호" });
    browser = await puppeteer.launch({ executablePath: exe, headless: true, args: ["--no-first-run"] });
    const page = await browser.newPage();
    page.on("pageerror", (e) => problem("화면 JS 오류", e.message || e));
    page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) problem("화면 콘솔 오류", m.text()); });
    page.on("response", (r) => { if (r.status() >= 500) problem(`요청 ${r.status()}`, r.url()); });
    await page.setViewport({ width: 1440, height: 900 });
    await page.goto(URL, { waitUntil: "load" });
    if (!(await pickPlace(page))) problem("장소 고르기 창이 안 뜸", "");
    await sleep(1500);
    const userCount = () => page.$$eval("#thread .msg.user", (x) => x.length);
    let baseUsers = await userCount();
    let thinkingSince = null;

    for (let step = 0; step < STEPS; step++) {
      const r = rnd();
      let act = "";
      try {
        const busy = await page.$eval("#say-go", (b) => b.dataset.mode === "stop").catch(() => false);
        if (busy && r < 0.15) { act = "멈추기 버튼"; await page.click("#say-go"); }
        else if (busy) { act = "기다림"; await sleep(1500); }
        else if (r < 0.45) {
          const t = pick(SAY); act = `채팅: ${t.slice(0, 30)}`;
          await page.click("#say"); await page.type("#say", t, { delay: 2 });
          if (rnd() < 0.5) await page.keyboard.press("Enter"); else await page.click("#say-go");
          sent++;
        } else if (r < 0.58) {
          const btns = await page.$$(".msg .chip:not(:disabled)");
          if (btns.length) {           // 고른 것도 내 말풍선으로 남음 (이미 처리된 확인이면 안 남음)
            act = "답 버튼"; const before = await userCount(); await pick(btns.slice(-3)).click();
            await sleep(1500); sent += (await userCount()) - before;
          }
        } else if (r < 0.62) { act = "해·달"; await page.click("#mode-toggle"); }
        else if (r < 0.65) { act = "AI 알약"; await page.click("#ai"); }
        else if (r < 0.71) {
          const rooms = await page.$$("#rooms .room");
          if (rooms.length) { act = "강의실 버튼"; await pick(rooms).click(); }
        } else if (r < 0.74) { act = "창 크기"; await page.setViewport(pick([{ width: 375, height: 812 }, { width: 1440, height: 900 }, { width: 1024, height: 700 }, { width: 1920, height: 1000 }])); }
        else if (r < 0.77) { act = "새로고침"; await page.reload({ waitUntil: "load" }); await sleep(1500); baseUsers = await userCount() - sent; }
        else if (r < 0.83) {
          const w = pick([{ radio: "Off" }, { radio: "On" }, { move: true, here: pick(["아리관301호", "아리관306호", "아리관607호"]) }]);
          act = `가상 사고 ${JSON.stringify(w)}`; await api("/api/assist/sim", w);
        } else { act = "가만히"; await sleep(2000); }
      } catch (e) { problem("조작 실패", `${act}: ${e.message}`); }
      log.push(act);
      await sleep(800);
      // 자동 검사
      const s = await page.evaluate(() => ({
        pending: [...document.querySelectorAll("#thread .msg.user.pending")].map((x) => x.textContent.slice(0, 30)),
        thinking: !!document.querySelector(".msg.thinking"),
        mode: document.querySelector("#say-go")?.dataset.mode,
        over: document.documentElement.scrollWidth - innerWidth,
        users: document.querySelectorAll("#thread .msg.user").length,
      })).catch(() => null);
      if (!s) continue;
      if (s.thinking) thinkingSince = thinkingSince ?? Date.now(); else thinkingSince = null;
      if (thinkingSince && Date.now() - thinkingSince > 90000) { problem("'생각하는 중'이 90초 넘게 남음"); thinkingSince = Date.now(); }
      if (!s.thinking && s.mode === "stop") problem("생각이 끝났는데 버튼이 멈추기 모양");
      if (s.over > 0) problem("가로 넘침", `${s.over}px`);
      if (!s.thinking && s.pending.length) {
        await sleep(3000);
        const still = await page.$$eval("#thread .msg.user.pending", (x) => x.map((y) => y.textContent.slice(0, 30)));
        if (still.length) problem("대기 표시가 남은 내 말풍선", still.join(" / "));
      }
      if (!s.thinking && s.users - baseUsers !== sent) { problem("보낸 말 수와 화면의 내 말풍선 수가 다름", `보냄 ${sent}, 화면 ${s.users - baseUsers}`); baseUsers = s.users - sent; }
      if (step % 20 === 0) await page.screenshot({ path: join(OUT, `step${step}.png`) });
    }
    await page.screenshot({ path: join(OUT, "last.png") });
  } finally {
    if (browser) await browser.close();
    server.kill();
    await sleep(1000);
    try { rmSync(data, { recursive: true, force: true }); } catch { /* 잠김 */ }
  }
  const lines = [`# 화면 실사용 시험 ${new Date().toLocaleString()}`, "", `- 걸음 ${STEPS}, 보낸 채팅 ${sent}`, `## 문제 ${probs.length}건`, ""];
  const by = {};
  for (const p of probs) (by[p.what] ||= []).push(p);
  for (const [w, ps] of Object.entries(by)) { lines.push(`- ${w} x${ps.length}`); for (const p of ps.slice(0, 3)) lines.push(`  - 걸음 ${p.step} (${log[p.step - 1] || ""}): ${p.detail}`); }
  lines.push("", "걸음 기록:", ...log.map((x, i) => `${i + 1}. ${x}`));
  writeFileSync(join(OUT, "report.md"), lines.join("\n"), "utf8");
  console.log(lines.slice(0, 30).join("\n"));
  console.log(OUT);
}
main().catch((e) => { console.error(e); process.exit(1); });
