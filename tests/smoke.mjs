// 화면 시험 (브라우저로): 가상 캠퍼스를 임시 기록 폴더로 띄우고, 이 PC의 Edge/Chrome을 화면 없이 움직여 확인한다.
// pytest에는 넣지 않음 (브라우저가 필요). exe를 만들기 전에:  node tests/smoke.mjs   (준비: npm install)
//   1. 화면이 JS 오류 없이 열림           2. 오른쪽 모니터에 점과 상태가 그려짐
//   3. "1시간 안 끊기게" → 확인 → 진행 중인 작업    4. "인터넷이 안 돼" → 확인 → 오른쪽에 고치는 중 종이와 결과
//   5. 휴대폰 너비(375px)에서 가로로 넘치지 않음
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import puppeteer from "puppeteer-core";

const PORT = 8799;
const URL = `http://127.0.0.1:${PORT}/`;
const BROWSERS = [
  process.env.NETDOC_BROWSER,
  "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Microsoft\\Edge\\Application\\msedge.exe",
  "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
  "/usr/bin/google-chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
].filter(Boolean);

const results = [];
const check = (name, ok, detail = "") => { results.push({ name, ok, detail }); console.log(`${ok ? "통과" : "실패"}  ${name}${detail ? "  " + detail : ""}`); };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitServer(ms) {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    try { if ((await fetch(URL)).ok) return true; } catch { /* 아직 안 켜짐 */ }
    await sleep(500);
  }
  return false;
}

async function send(page, text) {
  await page.click("#say");
  await page.type("#say", text);
  await page.keyboard.press("Enter");
}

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
  if (!exe) { console.log("Edge나 Chrome을 찾지 못했어요. NETDOC_BROWSER에 경로를 넣어 주세요"); process.exit(2); }
  try {          // 앞 시험의 서버가 남아 있으면 그 서버에 붙어 엉뚱한 결과가 남 (11/26 한 번 있었음)
    await fetch(URL);
    console.log(`${PORT}번 포트에 이미 서버가 있어요. 앞 시험이 끝났는지 확인하고 다시 실행해 주세요`);
    process.exit(2);
  } catch { /* 비어 있음 */ }
  const data = mkdtempSync(join(tmpdir(), "netdoc-smoke-"));
  const py = process.platform === "win32" ? "python" : "python3";
  const server = spawn(py, ["launcher.py", "--sim", "--no-browser", "--port", String(PORT)],
    { env: { ...process.env, NETDOC_DATA: data, PYTHONIOENCODING: "utf-8" }, stdio: "ignore" });
  let browser;
  try {
    check("가상 캠퍼스 서버 켜짐", await waitServer(30000));
    browser = await puppeteer.launch({ executablePath: exe, headless: true, args: ["--no-first-run"] });
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e.message || e)));
    page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource/.test(m.text())) errors.push(m.text()); });
    await page.setViewport({ width: 1440, height: 900 });
    await page.goto(URL, { waitUntil: "load" });
    check("시작할 때 장소 고르기 창", await pickPlace(page));

    // 2. 모니터
    const drawn = await page.waitForFunction(() => {
      const st = document.querySelector("#v-state")?.textContent || "";
      return st && st !== "-" && document.querySelectorAll("#trace polyline, #trace rect").length > 0;
    }, { timeout: 20000 }).then(() => true, () => false);
    const state = await page.$eval("#v-state", (e) => e.textContent);
    const fill = await page.$eval("#v-state", (e) => getComputedStyle(e).backgroundColor);
    check("모니터에 선과 상태가 그려짐", drawn, `상태 ${state}`);
    const filled = !/\/ 0\)$|rgba\(0, 0, 0, 0\)|transparent/.test(fill);
    check("상태 판이 색으로 채워짐 (좋음·보통·나쁨)", !["좋음", "보통", "나쁨", "끊김"].includes(state) || filled, fill);

    // 3. 지키기 부탁
    await send(page, "1시간 동안 절대 안 끊기게 해 줘");
    const asked = await page.waitForSelector(".msg .chip.yes:not(:disabled)", { timeout: 20000 }).then(() => true, () => false);
    check("부탁하면 확인 버튼이 뜸", asked);
    if (asked) {
      await page.click(".msg .chip.yes:not(:disabled)");
      const task = await page.waitForSelector("#tasks .task", { timeout: 15000 }).then(() => true, () => false);
      check("확인하면 진행 중인 작업이 생김", task);
      const cancel = await page.$("#tasks [data-cancel]");
      if (cancel) { await cancel.click(); await sleep(1500); }
    }

    // 4. 고장 고치기
    await send(page, "인터넷이 안 돼");
    const asked2 = await page.waitForFunction(() => {
      const ys = [...document.querySelectorAll(".msg .chip.yes:not(:disabled)")];
      return ys.length > 0;
    }, { timeout: 20000 }).then(() => true, () => false);
    if (asked2) {
      const ys = await page.$$(".msg .chip.yes:not(:disabled)");
      await ys[ys.length - 1].click();
    }
    const sheet = await page.waitForFunction(() => !document.querySelector("#session").hidden, { timeout: 30000 }).then(() => true, () => false);
    let why = "";
    if (!sheet) {      // 실패하면 마지막 대화를 남김
      const ms = await page.evaluate(async () => (await (await fetch("/api/assist/messages?after=0", { headers: { "X-NetDoc": "1" } })).json()).messages);
      why = ms.slice(-4).map((m) => `${m.role}: ${m.text.slice(0, 40)}`).join(" / ");
    }
    check("고치기를 부탁하면 오른쪽에 고치는 중 종이가 뜸", sheet, why);
    const verdict = await page.waitForFunction(() => !document.querySelector("#verdict").hidden, { timeout: 60000 }).then(() => true, () => false);
    const title = verdict ? await page.$eval("#v-title", (e) => e.textContent) : "";
    check("고치기 결과가 나옴", verdict, title);

    // 해·달 버튼: 밝은 화면(Dusk) ↔ 어두운 화면(Ribbon), 다시 켜도 기억
    const before = await page.evaluate(() => document.documentElement.dataset.mode);
    await page.click("#mode-toggle");
    const after = await page.evaluate(() => ({ m: document.documentElement.dataset.mode,
      dark: document.getElementById("theme-dark").media, light: document.getElementById("theme-light").media,
      bg: getComputedStyle(document.body).backgroundColor }));
    await page.reload({ waitUntil: "load" });
    const kept = await page.evaluate(() => document.documentElement.dataset.mode);
    const okMode = before !== after.m && (after.m === "dark" ? after.dark === "all" && after.light === "not all" : after.light === "all") && kept === after.m;
    check("해·달 버튼으로 밝은·어두운 화면이 바뀌고 기억됨", okMode, `${before} → ${after.m}, 다시 열어도 ${kept}`);

    // AI 알약: 해·달 버튼처럼 누르면 바로 바뀜. 임시 폴더라 키가 없으니 API로는 못 바꾸고 안내만 (실제 설정은 안 건드림)
    const aiBefore = await page.$eval("#ai-text", (e) => e.textContent);
    await page.click("#ai");
    await sleep(800);
    const aiAfter = await page.evaluate(() => ({ text: document.getElementById("ai-text").textContent,
      told: [...document.querySelectorAll(".msg.note")].some((n) => n.textContent.includes("키가 없어서")) }));
    check("AI 알약: 키가 없으면 바뀌지 않고 안내가 뜸", aiAfter.told && aiAfter.text === aiBefore, `${aiBefore} → ${aiAfter.text}`);

    // 5. 휴대폰 너비
    await page.setViewport({ width: 375, height: 812, isMobile: true });
    await sleep(800);
    const over = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    check("휴대폰 너비에서 가로로 넘치지 않음", over <= 0, over > 0 ? `${over}px 넘침` : "");

    check("화면 JS 오류 없음", errors.length === 0, errors.slice(0, 3).join(" | "));
  } finally {
    if (browser) await browser.close();
    const exited = new Promise((r) => server.once("exit", r));
    server.kill();
    await Promise.race([exited, sleep(5000)]);
    try { rmSync(data, { recursive: true, force: true }); } catch { /* 서버가 아직 파일을 쥐고 있으면 남김 */ }
  }
  const bad = results.filter((r) => !r.ok);
  console.log(`\n화면 시험: ${results.length - bad.length}/${results.length} 통과`);
  process.exit(bad.length ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(1); });
