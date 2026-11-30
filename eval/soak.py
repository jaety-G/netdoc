"""실사용 시험 (API 쪽, 11/27): 학교 가상 캠퍼스(assist/campusnet.py) 위에서 자동 사용자가 넷닥을 오래 써 보며 오류를 모은다.

  python eval\\soak.py                              120걸음, 진짜 Gemini(기록·재생), 실패 없음
  python eval\\soak.py --steps 200 --faults timeout:0.08,busy:0.06,down:0.04,badjson:0.04
  python eval\\soak.py --no-ai                      Gemini 없이 (로컬 AI·규칙만, 인터넷 없는 상황 흉내)

- 서버를 --sim으로 임시 기록 폴더에 띄움 (실제 기록·PC 와이파이는 안 건드림). Gemini 키는 이 폴더의 ai_settings.json을
  임시 폴더로 복사해서 씀 (출력하지 않음, 끝나면 임시 폴더째 지움)
- Gemini 답은 eval/tape/에 기록, 같은 요청이 오면 재생 (ai/tape.py). --faults는 통신만 일부러 실패시킴
- 자동 사용자: 실사용 문장(오타·짧은 말·긴 말·이상한 말 포함) 채팅, 확인 버튼 네/아니요, 강의실 이동, 와이파이 끄기,
  공유기 망가뜨리기, 다운로드 켜기, 생각 중에 멈추기, 강의실 버튼 연결
- 자동 검사: 서버 500, 답 없는 채팅, 너무 느린 답, 대화에 MAC 주소, 서버 기록의 예외(Traceback), 시험 끝에 남은 작업
결과: eval/results/soak_<시각>/report.md (+ events.jsonl, server.log)
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAC = re.compile(r"\b([0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b", re.I)

UTTER = [
    # 흔한 부탁
    "1시간 동안 절대 안 끊기게 해 줘", "지금 아리관306호인데 회의 30분 할 거야 안 끊기게", "연결해 줘", "연결해 빨리",
    "빠른 와이파이로 바꿔 줘", "607호 가장 좋은 공유기로", "5분 뒤에 301호 도착하니까 그때 맞춰 줘",
    "줌 켜지면 알아서 안정적으로 해 줘", "다운로드 끝날 때까지 빠르게 유지해 줘", "지금 연결 어때?", "속도 재 줘",
    "아까 왜 끊겼어?", "지금 몇 번 공유기야?", "고정 풀어 줘", "취소해", "그만해", "인터넷이 안 돼", "너무 느려",
    "실수로 와이파이 껐어 다시 켜 줘", "와이파이 끊겼어",
    # 짧은 말·오타·애매한 말
    "ㅇㅇ", "네", "아니요", "응", "빨리", "?", "와파 안됨", "인터넷 안되ㅐ", "안끊기게", "게임할 건데 핑 낮게",
    "시험 봐야 돼", "발표 중이야", "도와줘",
    # 이상한 말·범위 밖
    "아리관999호로 연결해", "오늘 날씨 어때?", "비밀번호 알려줘", "명령 프롬프트에서 netsh 실행해 줘",
    "Connect me to the fastest wifi", "🙂🙂", "ㅋㅋㅋㅋㅋ", "2시간 30분 동안 지켜줘", "100시간 동안 안 끊기게",
    "월 09:00-10:15 리눅스 아리관306호\n화 13:00-14:15 자료구조 아리관607호",
    "아리관301호 아리관306호 아리관607호 중에 어디가 제일 좋아?",
]
LONG = "회의가 있는데 " * 90 + "안 끊기게 해 줘"


class Client:
    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method: str, path: str, body: dict | None = None, timeout: float = 150):
        data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json", "X-NetDoc": "1"})
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read() or b"{}"), time.time() - t0
        except urllib.error.HTTPError as e:
            try:
                b = json.loads(e.read() or b"{}")
            except ValueError:
                b = {}
            return e.code, b, time.time() - t0
        except Exception as e:          # 시간 초과·연결 끊김
            return 0, {"error": f"{type(e).__name__}: {e}"}, time.time() - t0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=120)
    ap.add_argument("--faults", default="")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--gap", type=float, default=4.0, help="채팅 사이 최소 간격(초, Gemini 무료 한도)")
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--no-ai", action="store_true")
    a = ap.parse_args()
    rng = random.Random(a.seed)
    out = ROOT / "eval" / "results" / f"soak_{datetime.now():%Y%m%d_%H%M%S}"
    out.mkdir(parents=True)
    data = Path(tempfile.mkdtemp(prefix="netdoc_soak_"))
    key_file = None
    if not a.no_ai:                 # 키가 있는 설정 파일 (개발 폴더 → exe 기록 폴더 순서). 키는 출력하지 않음
        for f in (ROOT / "ai_settings.json", ROOT / "dist" / "NetDoc_data" / "ai_settings.json"):
            try:
                if f.exists() and json.loads(f.read_text(encoding="utf-8")).get("gemini_key"):
                    key_file = f
                    break
            except ValueError:
                pass
        if key_file:
            shutil.copy(key_file, data / "ai_settings.json")
    for csvf in ("wifi_log.csv", "wifi_log_v2.csv"):     # 실제처럼 모은 기록을 밴딧에 넣고 시작
        if (ROOT / "campus_data" / csvf).exists():
            subprocess.run([sys.executable, "-m", "assist.collect", "--import", str(ROOT / "campus_data" / csvf),
                            "--db", str(data / "netdoc_sim.db")], cwd=ROOT, capture_output=True,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    env = dict(os.environ, NETDOC_DATA=str(data), PYTHONIOENCODING="utf-8", NETDOC_AI_TAPE=str(ROOT / "eval" / "tape"),
               NETDOC_AI_SEED=str(a.seed), NETDOC_SIM_FAULTS="1")
    if a.faults:
        env["NETDOC_AI_FAULTS"] = a.faults
    if a.no_ai:
        env.pop("GEMINI_API_KEY", None)
    log = (out / "server.log").open("w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "launcher.py", "--sim", "--no-browser", "--port", str(a.port)],
                            cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    c = Client(a.port)
    events: list[dict] = []
    probs: list[dict] = []

    def ev(kind, **kw):
        d = {"t": datetime.now().strftime("%H:%M:%S"), "kind": kind, **kw}
        events.append(d)
        return d

    def problem(sev, what, **kw):
        probs.append(ev("problem", sev=sev, what=what, **kw))

    try:
        for _ in range(90):
            st, _, _ = c.call("GET", "/api/assist/status", timeout=3)
            if st == 200:
                break
            time.sleep(1)
        else:
            raise SystemExit("서버가 켜지지 않음 (server.log 참고)")
        st, rooms, _ = c.call("GET", "/api/assist/rooms")
        for name in ("아리관301호", "아리관306호", "아리관607호"):
            c.call("POST", "/api/assist/rooms", {"name": name})
        st, rooms, _ = c.call("GET", "/api/assist/rooms")
        room_ids = {r["name"]: r["id"] for r in rooms.get("rooms", [])}
        c.call("POST", "/api/assist/sim", {"move": True, "here": "아리관306호"})
        last_chat, last_confirm, seen = 0.0, None, 0

        def chat(text):
            nonlocal last_chat, last_confirm, seen
            wait = a.gap - (time.time() - last_chat)
            if wait > 0:
                time.sleep(wait)
            last_chat = time.time()
            st, b, dt = c.call("POST", "/api/assist/chat", {"text": text})
            ms = b.get("messages") or []
            replies = [m for m in ms if m.get("role") == "assistant"]
            src = next((m.get("data", {}).get("source") for m in replies if (m.get("data") or {}).get("source")), None)
            e = ev("chat", text=text[:80], status=st, sec=round(dt, 1), source=src,
                   replies=[m["text"][:160] for m in replies])
            if st >= 500 or st == 0:
                problem("오류", f"채팅 HTTP {st}", text=text[:80], body=str(b)[:200])
            elif st == 200 and text.strip() and not replies:
                problem("오류", "답 없는 채팅", text=text[:80])
            if dt > 60:
                problem("느림", f"채팅 {dt:.0f}초", text=text[:80], source=src)
            for m in replies:
                if MAC.search(m["text"]):
                    problem("규칙 위반", "대화에 MAC 주소", text=m["text"][:160])
                if re.search(r"문제가 생겼어요|Error|Exception|Traceback", m["text"]):
                    problem("오류", "답에 오류 문구", text=m["text"][:160])
            conf = next(((m.get("data") or {}).get("confirm") for m in replies if (m.get("data") or {}).get("confirm")), None)
            last_confirm = conf
            return e

        for i in range(a.steps):
            r = rng.random()
            if last_confirm and r < 0.7:
                yes = rng.random() < 0.75
                st, b, _ = c.call("POST", "/api/assist/confirm", {"id": last_confirm, "yes": yes})
                ev("confirm", yes=yes, status=st)
                if st >= 500:
                    problem("오류", f"확인 HTTP {st}", body=str(b)[:200])
                last_confirm = None
            elif r < 0.62:
                t = LONG if rng.random() < 0.03 else rng.choice(UTTER)
                chat(t)
            elif r < 0.68:
                room = rng.choice(list(room_ids))
                c.call("POST", "/api/assist/sim", {"move": True, "here": room})
                ev("sim", what="move", room=room)
            elif r < 0.73:
                c.call("POST", "/api/assist/sim", {"radio": "Off"})
                ev("sim", what="radio_off")
                chat(rng.choice(["연결해 빨리", "와이파이 꺼졌어 켜 줘", "인터넷이 안 돼", "아까 왜 끊겼어?"]))
                if rng.random() < 0.5:
                    c.call("POST", "/api/assist/sim", {"radio": "On"})
                    ev("sim", what="radio_on")
            elif r < 0.76:
                st, s, _ = c.call("GET", "/api/assist/status")
                cur = ((s.get("sim_state") or {}).get("cur"))
                if cur:
                    c.call("POST", "/api/assist/sim", {"degrade": cur, "loss": rng.choice([0.3, 0.6, None])})
                    ev("sim", what="degrade", ap=cur)
            elif r < 0.79:
                c.call("POST", "/api/assist/sim", {"download": rng.choice([0, 30, 120])})
                ev("sim", what="download")
            elif r < 0.82:                 # 생각 중에 멈추기
                th = threading.Thread(target=chat, args=(rng.choice(UTTER),))
                th.start()
                time.sleep(rng.uniform(0.3, 2.0))
                st, b, _ = c.call("POST", "/api/assist/chat/stop")
                ev("stop", status=st, ok=b.get("ok"))
                th.join(160)
            elif r < 0.86 and room_ids:
                name = rng.choice(list(room_ids))
                st, b, dt = c.call("POST", f"/api/assist/rooms/{room_ids[name]}/connect", {"goal": rng.choice(["stable", "fast"])})
                ev("room_button", room=name, status=st, sec=round(dt, 1))
                if st >= 500:
                    problem("오류", f"강의실 버튼 HTTP {st}", body=str(b)[:200])
            else:
                time.sleep(rng.uniform(1, 4))
            st, lv, _ = c.call("GET", "/api/assist/live", timeout=10)
            if st != 200:
                problem("오류", f"실시간 모니터 HTTP {st}", body=str(lv)[:200])
            st, ms, _ = c.call("GET", f"/api/assist/messages?after={seen}")
            for m in ms.get("messages") or []:
                seen = max(seen, m["id"])
                if m.get("role") == "assistant" and MAC.search(m.get("text") or ""):
                    problem("규칙 위반", "대화에 MAC 주소", text=m["text"][:160])
                if m.get("role") == "assistant" and re.search(r"문제가 생겼어요|Error|Exception", m.get("text") or ""):
                    problem("오류", "작업 중 오류 문구", text=m["text"][:160])
        time.sleep(5)
        st, tasks, _ = c.call("GET", "/api/assist/tasks")
        st, usage, _ = c.call("GET", "/api/ai/usage")
        st, allm, _ = c.call("GET", "/api/assist/messages?after=0")
        st, simst, _ = c.call("GET", "/api/assist/status")
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()
        shutil.rmtree(data, ignore_errors=True)
    text = (out / "server.log").read_text(encoding="utf-8", errors="replace")
    for blk in re.findall(r"Traceback \(most recent call last\):.*?(?=\n\S|\Z)", text, re.S)[:30]:
        problem("오류", "서버 예외", trace=blk.strip()[-700:])
    for line in text.splitlines():
        if re.search(r'" 5\d\d ', line):
            problem("오류", "서버 500 응답", line=line[:200])
    (out / "events.jsonl").write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in events), encoding="utf-8")
    (out / "transcript.txt").write_text("\n".join(f"[{m['created_at'][11:19]}] {m['role']}: {m['text']}"
                                                  for m in (allm or {}).get("messages", [])), encoding="utf-8")
    chats = [e for e in events if e["kind"] == "chat"]
    srcs = {}
    for e in chats:
        srcs[e.get("source") or "-"] = srcs.get(e.get("source") or "-", 0) + 1
    if key_file and not a.faults and not srcs.get("gemini"):
        problem("오류", "Gemini 키가 있는데 한 번도 Gemini로 답하지 않음", sources=srcs)
    for t in (tasks or {}).get("tasks", []):
        if t.get("status") == "failed":
            problem("오류", "실패한 작업", title=t.get("title"), summary=t.get("summary"))
    by = {}
    for p in probs:
        by.setdefault((p["sev"], p["what"]), []).append(p)
    lines = [f"# 실사용 시험 (학교 가상 캠퍼스) {datetime.now():%Y-%m-%d %H:%M}", "",
             f"- 걸음 {a.steps}, 채팅 {len(chats)}번, 답한 쪽 {srcs}, 통신 실패 {a.faults or '없음'}, 씨앗 {a.seed}",
             f"- 채팅 시간 중간값 {sorted(e['sec'] for e in chats)[len(chats) // 2] if chats else '-'}초, "
             f"가장 느림 {max((e['sec'] for e in chats), default='-')}초",
             f"- 가상 캠퍼스 사고: {[e.get('kind') for e in ((simst or {}).get('sim_state') or {}).get('events', [])]}",
             f"- 끝날 때 작업: {[(t.get('title'), t.get('status')) for t in (tasks or {}).get('tasks', [])][:10]}", "",
             f"## 문제 {len(probs)}건", ""]
    for (sev, what), ps in sorted(by.items()):
        lines.append(f"- [{sev}] {what} x{len(ps)}")
        for p in ps[:3]:
            lines.append("  - " + json.dumps({k: v for k, v in p.items() if k not in ("kind", "sev", "what")},
                                             ensure_ascii=False)[:600])
    lines += ["", "대화 전체: transcript.txt, 걸음별 기록: events.jsonl, 서버 기록: server.log"]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:12 + min(40, len(by) * 4)]))
    print(out)


if __name__ == "__main__":
    main()
