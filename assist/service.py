"""비서: 저장소·와이파이·밴딧·실행기·에이전트를 묶어 서버에 준다.

대화 한 번: 학생 말 저장 → 에이전트(생성형 AI, 안 되면 규칙) → 답이면 답, 계획이면 검사 → (오래 걸리거나 설정을
바꾸면 한 줄 확인) → 실행기 → 진행·결과가 대화에 계속 올라옴.
넷닥이 먼저 묻기: 보이는 공유기가 다른 강의실과 맞으면 "지금 ○○에 계세요?" (빠른 답 버튼)
고정 지키기: 강의실 버튼으로 고정한 공유기가 약해지거나 끊기거나 3시간이 지나면 고정을 풀어 Windows에 맡김
(고정한 채로 두면 그 공유기가 나빠질 때 끊김, 11/9 실제 PC).
"""
from __future__ import annotations

import random
import statistics
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timedelta

from . import bandit, plan as planlib, quality
from .agent import Agent, apply_choice, clarify, offline_reply
from .brain import Brain
from .clock import RealClock
from .db import AssistStore
from .runner import Runner

TICK_SEC = 30
BG_SAMPLE_MIN = 2              # 강의실에 있을 때 배경 측정 간격
RELEASE_QUALITY = 30           # 고정한 공유기 신호가 이보다 약하면 고정 풀기
LIVE_SEC = 2.0                 # 실시간 그림: 재는 간격 (화면이 보고 있을 때만, 공유기에 5번 응답 = 약 1초, 데이터 거의 안 씀)
LIVE_IDLE_SEC = 30             # 화면이 이만큼 안 물어보면 재기를 멈춤
LIVE_KEEP = 900                # 그림에 남기는 점 개수 (2초마다 → 30분, 11/30: 그래프를 끌어 지난 시간 보기)
NET_MAX_AGE = 5.0              # 연결 상태: 실시간 기록이 이보다 오래됐으면 새로 읽음
NET_KO = {"ok": "정상", "wifi_off": "와이파이 꺼짐", "wifi_hw_off": "와이파이가 기기 스위치로 꺼짐",
          "disconnected": "와이파이는 켜져 있지만 연결 안 됨", "no_answer": "공유기에 붙어 있지만 응답 없음",
          "no_internet": "공유기는 되는데 인터넷이 안 됨 (학교 와이파이 로그인이 풀렸을 수 있음)"}
NET_CHECK_SEC = 15.0           # 인터넷 확인(1KB)을 다시 쓰는 시간
YES = ("네", "응", "예", "좋아", "그래", "해 줘", "해줘", "ㅇㅇ", "ok", "오케이", "네, 해 주세요")
NO = ("아니", "아니요", "싫어", "됐어", "취소", "ㄴㄴ")


class Assistant:
    def __init__(self, store, llm=None, *, net=None, clock=None, hooks=None, rng=None, autostart: bool = True, wait_place: bool = False,
                 poll_sec: float | None = None, guard_sec: float | None = None):
        self.clock = clock or RealClock()
        if net is None:
            import sys
            from .net import LiveNet, SimNet
            net = LiveNet() if sys.platform == "win32" else SimNet(self.clock)
        self.net = net
        self.db = AssistStore(store)
        self.brain = Brain(net, self.db, self.clock, rng or random.Random())
        self.agent = Agent(llm)
        kw = {}
        if poll_sec is not None:
            kw["poll_sec"] = poll_sec
        if guard_sec is not None:
            kw["guard_sec"] = guard_sec
        self.runner = Runner(self.brain, self.db, self.clock, notify=self._task_note, hooks=hooks or {},
                             advisor=self.agent.advise if llm else None, **kw)
        self.runner.hooks.setdefault("offline", self.guard_offline)
        self.runner.hooks.setdefault("guard_mark", self._guard_mark)
        self.confirms: dict[str, dict] = {}         # 확인을 기다리는 계획
        self.draft: dict | None = None              # 되물은 것 (agent.clarify): 학생이 고른 답으로 이어서 채움
        self._stop = threading.Event()
        self._last_bg = None
        self._busy = threading.Lock()
        self._chat_seq = 0          # 부탁 번호 (멈추기용)
        self._thinking = 0          # 지금 AI가 생각 중인 부탁 번호, 없으면 0
        self._stopped = 0           # 이 번호까지는 멈춤: 늦게 온 답은 버림
        self.fix_job: str | None = None             # 대화로 시작한 고장 고치기·속도 개선 (server/orchestrator.py 작업)
        self._live = deque(maxlen=LIVE_KEEP)
        self._live_events = deque(maxlen=120)
        self._live_seen = 0.0
        self._live_lock = threading.Lock()
        self._live_thread: threading.Thread | None = None
        self._live_bssid: str | None = None
        self._live_mono = 0.0                       # 마지막 실시간 기록을 잰 때 (time.monotonic)
        self._asked_off = False                     # 와이파이 꺼짐을 이미 물었음 (켜질 때까지 다시 묻지 않음)
        self.db.prune(self.clock.now())
        # 넷닥을 켤 때마다 대화를 새로 시작 (11/30): 지난 대화는 DB에 남기고 화면·AI 문맥에는 이번에 켠 뒤 것만
        last = self.db.chat(0, 1)
        self._chat_start = last[0]["id"] if last else 0
        # 앱으로 켜면 장소를 고를 때까지 아무것도 하지 않음 (11/30 실사용: '지금 어디 계세요?' 창이 떠 있는 동안
        # 지난 작업·배경 측정이 먼저 돌아 다른 장소 기록이 섞임). set_here가 불리면 시작
        self.need_place = wait_place
        if not wait_place:
            self._resume()
        if autostart:
            threading.Thread(target=self._loop, name="assist-tick", daemon=True).start()

    # ---------------------------------------------------------------- 시작·끝
    def _resume(self) -> None:
        """넷닥을 끌 때 작업을 모두 취소하므로 (11/30) 이어서 할 것은 없음. 갑자기 꺼져(전원·충돌) 남은 작업도 이어 하지 않고 취소로 정리"""
        for t in self.db.tasks(("waiting", "running"), limit=50):
            old = self.runner.submit(t["plan"], task_id=t["id"], created_at=t["created_at"], start=False)
            old.summary = "넷닥이 꺼져서 취소했어요"
            self.runner._set(old, "cancelled")
        # 갑자기 꺼져 공유기 고정이 남았을 수 있음. 켜자마자 풀면 다시 연결하느라 끊기므로 (11/30 실사용: 켤 때마다 끊김)
        # 지금 그 공유기에 그대로 붙어 있으면 '남은 고정'으로 표시만 해 두고, 끊기거나 신호가 약해질 때 _watch_pin이 품
        evs = [e for e in self.db.events(self.clock.now() - timedelta(days=7))
               if e["kind"] in ("connect", "move", "pin", "release")]
        if evs and evs[-1]["kind"] != "release":
            try:
                cur = self.net.current()
                if cur.get("connected") and str(cur.get("bssid") or "").lower() == str(evs[-1]["bssid"] or "").lower():
                    self.brain.pinned_by = "leftover"
            except Exception:
                pass

    def stop(self) -> None:
        """넷닥을 끄면 하던 작업을 모두 바로 취소하고 고정을 풂 (11/30: 다음에 켤 때 남은 작업·고정을 정리하느라 끊기지 않게).
        창 닫기(X)·Ctrl+C·로그오프에서도 불림 (server/main.py). 두 번 불려도 한 번만"""
        if getattr(self, "_stopped_all", False):
            return
        self._stopped_all = True
        self._stop.set()
        for t in self.runner.active():
            t.cancel_ev.set()
            t.summary = "넷닥을 꺼서 취소했어요"
            self.runner._set(t, "cancelled")    # 작업 스레드가 정리하기 전에 프로그램이 끝날 수 있어 바로 기록
        if self.brain.pinned_by:
            try:
                self.brain.release(force=True)
            except Exception:
                pass

    # ---------------------------------------------------------------- 대화
    def say(self, text: str, data: dict | None = None) -> int:
        return self.db.add_chat("assistant", text, self.clock.now(), data)

    def _task_note(self, task, text: str, kind: str) -> None:
        if kind == "offer":         # '느려' 1단계로 안 빨라짐: 2단계(설정까지)를 버튼으로 권함 (11/30)
            self.say(text + ". 노트북 설정까지 고쳐 볼까요? (1~2분)",
                     {"task": task.id, "kind": "offer", "title": task.plan.get("title"), "quick": ["설정까지 고쳐 줘"]})
            return
        self.say(text, {"task": task.id, "kind": kind, "title": task.plan.get("title")})

    def messages(self, after: int = 0) -> list[dict]:
        return self.db.chat(max(after, self._chat_start))

    def chat(self, text: str) -> list[dict]:
        """학생 말 하나 처리. 반환: 새로 생긴 메시지들 (학생 말 포함)"""
        text = (text or "").strip()[:500]
        if not text:
            return []
        first = self.db.add_chat("user", text, self.clock.now())
        self._chat_seq += 1
        self._handle(text, self._chat_seq)
        return self.db.chat(first - 1)

    def stop_chat(self) -> bool:
        """생각 중인 부탁을 멈춤. AI 답이 늦게 와도 버리고 아무것도 하지 않음. 생각 중이 아니면 False"""
        if not self._thinking or self._stopped >= self._thinking:
            return False
        self._stopped = self._thinking
        self.say("멈췄어요.")
        return True

    def _wait_ap_switch(self, max_sec: float = 4.0) -> None:
        """공유기를 옮기는 몇 초 동안은 채팅 AI 호출을 잠깐 미뤄 API 끊김을 피함"""
        if self.brain.lock.acquire(blocking=False):
            self.brain.lock.release()
            return
        deadline = time.monotonic() + max_sec
        while time.monotonic() < deadline:
            if self.brain.lock.acquire(timeout=0.15):
                self.brain.lock.release()
                return

    def _handle(self, text: str, seq: int = 0) -> None:
        with self._busy:
            ask = self._prepare(text)
        if ask is None:
            return
        # 공유기 이동 중이면 이동이 끝날 때까지 최대 몇 초 기다린 뒤 연결 상태 확인·AI 호출
        self._wait_ap_switch(4.0)
        if seq and self._stopped >= seq:
            return
        # 연결 상태부터 (11/27): 인터넷이 안 되는데 연결 이야기면 AI(로컬은 40초쯤) 없이 규칙으로 바로
        ns = self.net_state()
        if ns["state"] != "ok":
            r = offline_reply(text, ns["state"], ask.get("here"))
            if r:
                with self._busy:
                    self._apply(text, r)
                return
            ask["context"] = f"[연결 상태] {ns['text']}\n" + ask["context"]
        ask["online"] = ns["state"] == "ok"      # 연결돼 있으면 Gemini만, 끊겨 있으면 로컬 AI만 (11/27)
        # AI는 잠금 밖에서: 멈추면 다음 부탁이 이 답을 기다리지 않음
        self._thinking = seq
        try:
            r = self.agent.respond(text, **ask)
        finally:
            self._thinking = 0
        if seq and self._stopped >= seq:
            return
        with self._busy:
            self._apply(text, r)
            if ask.get("online"):
                self._tell_ai_trouble()

    def ai_why(self) -> str:
        """연결돼 있는데 Gemini를 못 쓰는 짧은 이유 (알약·안내용): 키 없음 / 키 오류 / Gemini 한도 / Gemini 쉬는 중 / '' """
        llm = self.agent.llm
        skip = getattr(llm, "_skip_reason", None)
        if not skip:
            return ""
        try:
            r = skip()
        except Exception:
            return ""
        if not r or r == "외부 AI 꺼짐":
            return ""
        if r == "키 없음":
            return "키 없음"
        if "키" in r:
            return "키 오류"
        if "429" in r or "quota" in r.lower() or "사용량" in r:
            return "Gemini 한도"
        return "Gemini 쉬는 중"

    def _tell_ai_trouble(self) -> None:
        """Gemini 한도·키 문제는 대화에 한 번만 알림 (11/27). 잠깐 쉬는 것(붐빔·시간 초과)은 알리지 않음"""
        why = self.ai_why()
        if why in ("Gemini 한도", "키 오류", "키 없음") and why != getattr(self, "_told_ai", ""):
            self.say({"Gemini 한도": "오늘 Gemini 무료 사용량을 다 쓴 것 같아요. 당분간은 흔한 부탁만 규칙으로 처리해요.",
                      "키 오류": "Gemini 키가 맞지 않아요. 아래 개발 도구의 외부 AI에서 키를 확인해 주세요. 그동안은 흔한 부탁만 규칙으로 처리해요.",
                      "키 없음": "Gemini 키가 없어서 흔한 부탁만 규칙으로 처리해요. 아래 개발 도구의 외부 AI에서 키를 넣으면 더 많은 부탁을 알아들어요."}[why],
                     {"source": "rule", "kind": "ai"})
        self._told_ai = why if why in ("Gemini 한도", "키 오류", "키 없음") else ""

    def _prepare(self, text: str) -> dict | None:
        """네/아니요면 바로 처리하고 None, 아니면 AI에 줄 문맥"""
        low = text.lower().strip(" .!?~")
        if self.draft:              # 방금 되물은 것의 답이면 이어서 채움 (11/30). 선택지가 아닌 말이면 새 부탁으로
            d, self.draft = self.draft, None
            res = apply_choice(d, text, [r["name"] for r in self.db.rooms()])
            if res is not None:
                if "plan" in res:
                    self._start_plan(res["plan"], "", {"source": "rule"})
                elif "ask" in res:
                    self._ask(res["ask"], {"source": "rule"})
                elif "cancel" in res:
                    ok = self.runner.cancel(res["cancel"])
                    self.say("취소할게요." if ok else "그 작업은 이미 끝났어요.", {"source": "rule"})
                else:
                    self.say("알겠어요, 그대로 둘게요.", {"source": "rule"})
                return None
        # 확인을 기다리는 계획이 있으면 네/아니요로 먼저
        if self.confirms:
            pid = next(reversed(self.confirms))
            if low in YES or low.startswith("네") and len(low) <= 8:
                self.confirm(pid, True)
                return None
            if low in NO or low.startswith("아니") and len(low) <= 8:
                self.confirm(pid, False)
                return None
        rooms = [r["name"] for r in self.db.rooms()]
        here = self._here_name()
        tasks = [t.view() for t in self.runner.active()]
        ctx = self.context()
        hist = "\n".join(f"{'학생' if m['role'] == 'user' else '넷닥'}: {m['text']}" for m in self.db.chat(self._chat_start)[-7:-1])
        return {"context": ctx, "rooms": rooms, "here": here, "tasks": tasks, "history": hist,
                "aps": self.ap_names()}

    def _apply(self, text: str, r: dict) -> None:
        rooms = [x["name"] for x in self.db.rooms()]
        meta = {"source": r.get("source"), "model": r.get("model"), "ms": r.get("ms")}
        if r.get("invented"):
            meta["invented"] = r["invented"]
        a = r["action"]
        if a == "plan":
            try:
                p = planlib.validate(r["plan"], rooms) if r.get("source") == "rule" else r["plan"]
            except planlib.PlanError as e:
                why = "연결 유지는 최대 24시간까지예요" if "until.minutes" in str(e) else "넷닥이 할 수 있는 범위를 넘어요"
                self.say(f"그 부탁은 그대로는 할 수 없어요 ({why}). 조금 바꿔서 말해 주세요.", meta | {"error": str(e)[:120]})
                return
            q = clarify(dict(r, plan=p), text, rooms, [t.view() for t in self.runner.active()])
            if q.get("action") == "ask":        # 불확실: 한 가지만 되물음 (11/30)
                self._ask(q, meta)
                return
            if r.get("source") == "local":      # 로컬 AI가 만든 계획은 무엇이든 실행 전에 확인 (12/2: 작은 모델이 질문·잡담을 계획으로 읽음)
                p = dict(p, ask_first=True)
            self._start_plan(p, r.get("reply") or "", meta)
        elif a == "cancel":
            q = clarify(r, text, rooms, [t.view() for t in self.runner.active()])
            if q.get("action") == "ask":
                self._ask(q, meta)
                return
            if r.get("source") == "local":      # 로컬 AI의 취소도 확인 (12/2: '프롬프트 다 삭제해'를 취소로 읽음)
                t = next((x for x in self.runner.active() if x.id == str(r.get("cancel_id") or "")), None)
                if t:
                    name = (t.plan.get("title") or planlib.describe(t.plan))[:24]
                    self._ask({"reply": f"'{name}' 작업을 취소할까요?", "quick": ["취소해", "아니요"],
                               "draft": {"kind": "cancel", "ids": [t.id], "options": ["취소해", "아니요"], "asked": 1}}, meta)
                    return
            ok = self.runner.cancel(str(r.get("cancel_id") or ""))
            self.say(r.get("reply") if ok else "취소할 작업을 찾지 못했어요.", meta)
        else:
            if a == "answer" and r.get("rule_answer"):
                self.say(self.rule_answer(r.get("kind") or "summary", r.get("fallback")), meta)
                return
            self.say(r.get("reply") or "잘 모르겠어요.", meta | {"quick": r.get("quick") or []})

    def _ask(self, q: dict, meta: dict) -> None:
        """되묻기: 질문 하나 + 고를 답 버튼. 계획이면 지금까지 이해한 계획 한 줄도 보여 줌"""
        self.draft = q["draft"]
        extra = {"quick": q["quick"], "ask": True}
        if self.draft.get("kind") == "plan":
            extra["plan_text"] = planlib.describe(self.draft["plan"])
        self.say(q["reply"], meta | extra)

    def _start_plan(self, p: dict, reply: str, meta: dict) -> None:
        p = planlib.resolve(p, self.clock.now())
        line = planlib.describe(p)
        if p.get("strict") and "회선" not in reply:
            reply = (reply + " " if reply else "") + "학교 회선 자체가 끊기는 것까지는 막지 못해요."
        if p.get("new_room") and p.get("room") and p["room"] not in reply:
            reply = f"{p['room']}은(는) 처음 듣는 강의실이에요. 새로 추가하고 할게요." + (" " + reply if reply else "")
        if planlib.needs_confirm(p):
            pid = uuid.uuid4().hex[:8]
            self.confirms[pid] = {"kind": "plan", "plan": p}
            self.say((reply + "\n" if reply else "") + "이렇게 할까요?",
                     meta | {"confirm": pid, "quick": ["네, 해 주세요", "아니요"], "plan_text": line})
            return
        tid = uuid.uuid4().hex[:8]       # 실행기가 먼저 말하지 않게 답을 먼저 남기고 시작
        self.say(reply or f"알겠어요. {line}.", meta | {"task": tid, "plan_text": line, "kind": "start"})
        self.runner.submit(p, task_id=tid)

    def confirm(self, pid: str, yes: bool) -> dict:
        c = self.confirms.pop(pid, None)
        if not c:
            return {"ok": False}
        if not yes:
            self.say("알겠어요, 하지 않을게요.")
            return {"ok": True, "started": False}
        p = planlib.resolve(c["plan"], self.clock.now())       # '5분 뒤'는 확인한 때부터
        tid = uuid.uuid4().hex[:8]
        self.say("시작할게요. 진행 중인 작업에서 언제든 취소할 수 있어요.", {"task": tid, "kind": "start"})
        self.runner.submit(p, task_id=tid)
        return {"ok": True, "started": True, "task": tid}

    # ---------------------------------------------------------------- AI에게 주는 기록
    def _here_name(self) -> str | None:
        rid = self.brain.here()
        r = self.db.room(rid) if rid else None
        return r["name"] if r else None

    def ap_names(self) -> dict[str, str]:
        """지금 보이는 연결할 수 있는 공유기: 이름 → 주소 (AI에게는 이름만, 5초 동안 다시 쓰는 값)"""
        now = time.monotonic()
        if not getattr(self, "_names_at", None) or now - self._names_at > 5:
            aps = self.net.scan(fresh=False).get("aps") or []
            shown = {self.brain.ap_name(a["bssid"], a.get("band"), a.get("label")): a["bssid"] for a in aps}
            # AI가 대역이나 장소 이름을 빼고 '2번 공유기'라고만 써도 알아듣게 (화면·문맥에는 전체 이름만)
            alias = {}
            for a in aps:
                for band in (None, a.get("band")):
                    alias[self.brain.ap_name(a["bssid"], band, a.get("label"))] = a["bssid"]
                    alias[self.brain.ap_name(a["bssid"], band, a.get("label"), short=True)] = a["bssid"]
            self._names_cache = alias | shown
            self._names_shown = list(shown)
            self._names_at = now
        return self._names_cache

    def context(self) -> str:
        now = self.clock.now()
        cur = self.net.current()
        lines = [f"[지금] {now.strftime('%Y-%m-%d')}({'월화수목금토일'[now.weekday()]}) {now.strftime('%H:%M')}"]
        recent = self.db.samples(now - timedelta(minutes=15))
        last = recent[-1] if recent else None
        if cur.get("connected"):
            lq = quality.text({"connected": bool(last["connected"]), "rtt_ms": last["rtt_ms"], "loss": last["loss"] or 0,
                               "jitter_ms": last["jitter_ms"]}) if last else "아직 안 잼"
            # 개인정보: 개인 핫스팟·집 와이파이 이름(SSID)은 외부 AI로 보내지 않고 공유기 이름만 전달
            lines.append(f"[지금 연결] {self.brain.ap_name(cur.get('bssid'), cur.get('band'))}, "
                         f"신호 {cur.get('quality')}%, 최근 품질 {lq}, 고정 {'함' if self.brain.pinned_by else '안 함'}")
        else:
            lines.append("[지금 연결] 와이파이 연결 안 됨")
        here = self._here_name()
        lines.append(f"[지금 강의실] {here or '모름'}")
        rooms = self.db.rooms()
        room_key = (tuple((r["id"], r["name"], r.get("obs", 0)) for r in rooms), now.hour)
        cached_rooms = getattr(self, "_rooms_ctx_cache", None)
        if cached_rooms and cached_rooms[0] == room_key and time.monotonic() - cached_rooms[1] < 15:
            rooms_line = cached_rooms[2]
        else:
            def room_line(r):        # 기록 수와 점수를 헷갈리지 않게 (11/27 시험: Gemini가 '기록 230'을 '230점'으로 답함)
                post = bandit.posterior(self.db.obs(r["id"]), "stable", now) if r.get("obs") else {}
                best = max((e["mean"] for e in post.values()), default=None)
                return f"{r['name']}(학습 기록 {r['obs']}개" + (f", 가장 좋은 공유기 안정 {best * 100:.0f}점)" if best is not None else ")")
            rooms_line = ", ".join(room_line(r) for r in rooms[:8]) or "없음"
            self._rooms_ctx_cache = (room_key, time.monotonic(), rooms_line)
        lines.append("[강의실] " + rooms_line)
        if here:
            rid = self.brain.here()
            post = bandit.posterior(self.db.obs(rid), "stable", now)
            fast = bandit.posterior(self.db.obs(rid), "fast", now)
            top = sorted(post.items(), key=lambda kv: -kv[1]["mean"])[:4]
            if top:
                lines.append(f"[{here} 공유기 학습 (안정 점수 0~100, 기록 수)] " + "; ".join(
                    f"{self.brain.ap_name(b)} {e['mean'] * 100:.0f}점 {e['raw']}번"
                    + (f", 속도 점수 {fast[b]['mean'] * 100:.0f}점" if b in fast and fast[b]["raw"] else "")
                    for b, e in top))
        self.ap_names()
        if self._names_shown:
            lines.append("[공유기 이름] " + ", ".join(self._names_shown))
        act = self.runner.active()
        lines.append("[진행 중인 작업] " + ("; ".join(f"{t.id}: {planlib.describe(t.plan)} ({t.status})" for t in act)
                                         or "없음"))
        ev = self.db.events(now - timedelta(hours=3))[-15:]
        if ev:
            ko = {"connect": "연결", "connect_fail": "연결 실패", "move": "옮김", "drop": "끊김", "release": "고정 풀기",
                  "pin": "고정"}
            lines.append("[최근 3시간 사건] " + "; ".join(
                f"{e['created_at'][11:16]} {ko.get(e['kind'], e['kind'])} {self.brain.ap_name(e['bssid'])}"
                + (f"({e['detail'].get('why')})" if e["detail"].get("why") else "") for e in ev))
        if here:
            lines.append(f"[최근 측정 · {here}] " + self._sample_summary(now, self.brain.here()))
        lines.append("[최근 측정 · 모든 장소] " + self._sample_summary(now))
        return "\n".join(lines)

    def _sample_summary(self, now, room_id: int | None = None) -> str:
        """room_id가 있으면 그 강의실 기록만 (12/1: 모든 장소를 합쳐 '705호 기록'처럼 보이던 것)"""
        out = []
        for label, since, until in (("최근 1시간", now - timedelta(hours=1), now),
                                    ("오늘", now.replace(hour=0, minute=0, second=0), now),
                                    ("지난 7일", now - timedelta(days=7), now)):
            ss = self.db.samples(since, room_id)
            if not ss:
                continue
            drops = sum(1 for s in ss if not s["connected"])
            bad = sum(1 for s in ss if s["connected"] and quality.state(
                {"connected": True, "rtt_ms": s["rtt_ms"], "loss": s["loss"] or 0, "jitter_ms": s["jitter_ms"]}) == "나쁨")
            rtts = [s["rtt_ms"] for s in ss if s["rtt_ms"] is not None]
            downs = [s["down_mbps"] for s in ss if s["down_mbps"]]
            out.append(f"{label}: 측정 {len(ss)}번, 끊김 {drops}번, 나쁨 {bad}번"
                       + (f", latency 중앙값 {statistics.median(rtts):.0f}ms" if rtts else "")
                       + (f", 속도 중앙값 {statistics.median(downs):.0f}Mbps" if downs else ""))
        return "; ".join(out) or "기록 없음"

    def rule_answer(self, kind: str = "summary", fallback: str | None = None) -> str:
        """AI 없이 기록으로만 답 (12/1): now 지금 상태(실시간 값), why 끊긴 이유(사건), summary 지금 강의실 요약.
        fallback이면 질문에 딱 맞는 답이 아닐 수 있다고 앞에 알림"""
        now = self.clock.now()
        rid, here = self.brain.here(), self._here_name()
        place = f"{here} " if here else ""
        pre = f"{fallback} 정확히 답하기 어려워서 기록만 보여 드려요. " if fallback else ""
        if kind == "now":
            last = self._live[-1] if self._live and time.monotonic() - self._live_mono <= 30 else None
            if last:
                if not last.get("on"):
                    return pre + "지금 와이파이에 연결돼 있지 않아요."
                v = [f"latency {last['rtt']:.0f}ms" if last.get("rtt") is not None else "",
                     f"jitter {last['jitter']:.0f}ms" if last.get("jitter") is not None else "",
                     f"packet loss {last['loss'] * 100:.0f}%" if last.get("loss") is not None else ""]
                return pre + (f"지금 {last.get('ap') or '공유기'} 연결 상태는 '{last['state']}'이에요 ("
                              + ", ".join(x for x in v if x) + ").")
            kind = "summary"        # 실시간 값이 없으면 (화면이 닫혀 있음) 기록 요약으로
        ev = [e for e in self.db.events(now - timedelta(hours=3)) if e["kind"] in ("drop", "move", "connect_fail")
              and (rid is None or e.get("room_id") in (rid, None))]
        head = f"{place}기록 · " + self._sample_summary(now, rid) if rid else self._sample_summary(now)
        if not ev:
            return pre + f"최근 3시간 동안 {place}넷닥이 본 끊김·옮김은 없어요. {head}"
        last = ev[-1]
        ko = {"drop": "끊김", "move": "옮김", "connect_fail": "연결 실패"}
        return pre + (f"최근 3시간 {place}사건 {len(ev)}번, 마지막은 {last['created_at'][11:16]} {ko[last['kind']]}"
                      f"({self.brain.ap_name(last['bssid'])})예요. {head}. 자세한 원인은 AI가 켜지면 물어봐 주세요.")

    def clear_history(self) -> dict:
        """대화·측정·사건·완료 작업 기록을 비움 (강의실과 학습 기록은 유지)"""
        with self._busy:
            for t in self.runner.active():
                self.runner.cancel(t.id)
            self.confirms.clear()
            self.draft = None
            self.db.clear_history()
            self._live.clear()
            self._live_events.clear()
            self._live_bssid = None
            self._chat_start = 0
            self._rooms_ctx_cache = None
        return {"ok": True}

    def reset_demo(self) -> dict:
        """시뮬레이션 시연 초기화 (실제 PC에서는 거부)"""
        if not getattr(self.net, "sim", False):
            raise RuntimeError("시뮬레이션(가상 캠퍼스)에서만 데모 초기화를 쓸 수 있어요")
        with self._busy:
            for t in self.runner.active():
                self.runner.cancel(t.id)
            self.confirms.clear()
            self.draft = None
            self.fix_job = None
            self.db.clear_all()
            self.brain.set_room(None)
            self.brain.pinned_by = None
            self._live.clear()
            self._live_events.clear()
            self._live_bssid = None
            self._chat_start = 0
            self._rooms_ctx_cache = None
        return {"ok": True}

    # ---------------------------------------------------------------- 강의실 버튼
    def rooms(self) -> list[dict]:
        here = self.brain.here()
        return [dict(r, here=r["id"] == here) for r in self.db.rooms()]

    def add_room(self, name: str) -> dict:
        return self.db.add_room(name, self.clock.now())

    def set_here(self, room_id: int | None) -> dict:
        """시작할 때 사용자가 고른 지금 장소 (11/30): 연결은 하지 않고 장소만. None = 학교 밖·모름"""
        if room_id is not None and not self.db.room(room_id):
            raise KeyError(room_id)
        self.brain.set_room(room_id)
        if self.need_place:
            self.need_place = False
            self._resume()
        return {"here": self._here_name()}

    def press_room(self, room_id: int, goal: str = "stable") -> dict:
        """강의실 버튼: 밴딧 1순위에 바로 연결 (뒤에서), 결과는 대화로"""
        r = self.db.room(room_id)
        if not r:
            raise KeyError(room_id)
        self.brain.set_room(room_id)
        p = planlib.validate({"room": r["name"], "goal": goal, "when": {"type": "now"},
                              "steps": [{"do": "connect_best"}], "title": f"{r['name']} 연결"})
        tid = uuid.uuid4().hex[:8]
        self.say(f"{r['name']}에서 가장 알맞은 공유기에 연결할게요.", {"task": tid, "kind": "start"})
        self.runner.submit(planlib.resolve(p, self.clock.now()), task_id=tid)
        return {"ok": True, "task": tid, "room": r}

    # ---------------------------------------------------------------- 주기적으로
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                pass
            if self.clock.sleep(TICK_SEC, self._stop):
                break

    def tick(self) -> None:
        if self.need_place:
            return
        now = self.clock.now()
        self._watch_pin(now)
        self._background(now)

    def _watch_pin(self, now) -> None:
        if not self.brain.pinned_by or self.brain.guard_owner or self.runner.active():
            return
        cur = self.net.current()
        why = None
        if not cur.get("connected"):
            why = "고정한 공유기와 연결이 끊겨서"
        elif int(cur.get("quality") or 0) < RELEASE_QUALITY:
            why = "고정한 공유기 신호가 약해져서"
        elif self.brain.room_at and self.brain.here() is None and self.brain.pinned_by != "leftover":
            why = "강의실을 고른 지 오래돼서"
        if why:
            self.brain.release(force=True, room_id=self.brain.room_id)
            self.say(f"{why} 고정을 풀었어요. 이제 Windows가 공유기를 고릅니다.", {"kind": "release"})

    def _background(self, now) -> None:
        """강의실에 있고 지키는 작업이 없을 때 가끔 재서 배운다 (약 2초, 데이터 거의 안 씀)"""
        rid = self.brain.here()
        if not rid or self.brain.guard_owner:
            return
        if self._last_bg and now - self._last_bg < timedelta(minutes=BG_SAMPLE_MIN):
            return
        self._last_bg = now
        self.brain.measure(rid, None, learn_weight=0.3)

    # ---------------------------------------------------------------- 실시간 그림 (채팅 옆 네트워크 상태)
    def live(self) -> dict:
        """화면이 2초마다 부른다. 부르는 동안만 뒤에서 잰다 (화면을 닫으면 30초 뒤 멈춤)"""
        self._live_seen = time.monotonic()
        if self.need_place:         # 장소를 고르기 전엔 재지도 않음 (11/30: 뒤 화면이 돌아가 보여 헷갈림)
            return {"points": [], "events": [], "now": None, "moving": False, "here": None, "pinned": False,
                    "guarding": False, "tasks": [], "ai_why": self.ai_why(), "ai": self._ai_state(),
                    "sim": bool(getattr(self.net, "sim", False)), "fix_job": self.fix_job, "need_place": True}
        with self._live_lock:
            if self._live_thread is None or not self._live_thread.is_alive():
                self._live_thread = threading.Thread(target=self._live_loop, name="assist-live", daemon=True)
                self._live_thread.start()
        pts = list(self._live)
        last = pts[-1] if pts else None
        act = self.runner.active()
        return {"points": pts, "events": list(self._live_events), "now": last,
                "moving": bool(getattr(self, "_live_moving", False)),
                "here": self._here_name(), "pinned": bool(self.brain.pinned_by),
                "guarding": bool(self.brain.guard_owner), "tasks": [planlib.describe(t.plan) for t in act][:3],
                "ai_why": self.ai_why(),
                "ai": self._ai_state(), "sim": bool(getattr(self.net, "sim", False)), "fix_job": self.fix_job}

    def _live_loop(self) -> None:
        while not self._stop.is_set() and time.monotonic() - self._live_seen < LIVE_IDLE_SEC:
            try:
                self.live_sample()
            except Exception:
                pass
            self._stop.wait(LIVE_SEC)

    def live_sample(self) -> dict | None:
        # 넷닥이 공유기를 옮기는 중이면 재지 않음: 같은 와이파이 잠금을 번갈아 잡아 옮기기가 늦어짐 (11/25 실제 PC 40초)
        if not self.brain.lock.acquire(blocking=False):
            self._live_moving = True
            return None
        self.brain.lock.release()
        self._live_moving = False
        sc = self.net.scan(fresh=False)
        if sc.get("error"):         # 공유기 목록 읽기 실패한 순간은 '끊김'으로 그리지 않음 (11/27 시험)
            return None
        cur = sc["current"]
        q = self.net.probe(count=5) if cur.get("connected") else {"connected": False, "loss": 1.0}
        now = self.clock.now()
        b = cur.get("bssid") if cur.get("connected") else None
        name = self.brain.ap_name(b, short=True) if b else None     # 대역·강의실은 화면이 따로 보여 줌 (모니터는 짧은 이름, 11/30)
        # 상태 판단의 packet loss는 같은 공유기의 바로 앞 기록과 합쳐 ping 10번으로 (5번 중 1번만 놓쳐도 20% '나쁨'이 되지 않게, 11/26)
        sq = q
        prev = self._live[-1] if self._live else None
        if b and prev and prev.get("on") and b == self._live_bssid and prev.get("loss") is not None and q.get("loss") is not None:
            sq = dict(q, loss=(prev["loss"] + q["loss"]) / 2)
        p = {"t": now.strftime("%H:%M:%S"), "on": bool(b), "ap": name, "band": cur.get("band"),
             "signal": cur.get("quality") if b else None, "rtt": q.get("rtt_ms"), "jitter": q.get("jitter_ms"),
             "loss": q.get("loss"), "state": quality.state(sq) if b else "끊김"}
        if self._live and b != self._live_bssid:
            self._live_events.append(self._live_change(now, b, name))
        self._live_bssid = b
        self._live.append(p)
        self._live_mono = time.monotonic()
        return p

    def net_state(self, max_age: float = NET_MAX_AGE) -> dict:
        """연결 상태를 한 곳에서 (11/27): ok / wifi_off / wifi_hw_off / disconnected / no_answer.
        화면이 열려 있으면 2초마다 재는 실시간 기록을 그대로 쓰고, 오래됐으면 연결 정보를 새로 읽음.
        연결이 없을 때만 와이파이 켜짐 여부(radio.ps1, 약 0.5초)를 봄"""
        last = self._live[-1] if self._live else None
        if last and time.monotonic() - self._live_mono <= max_age:
            on, loss = bool(last.get("on")), last.get("loss")
        else:
            on, loss = None, None
            for _ in range(2):      # 공유기 목록 읽기 실패(error)를 '연결 끊김'으로 착각하지 않게 한 번 더 (11/27 시험)
                try:
                    sc = self.net.scan(fresh=False)
                except Exception as e:
                    sc = {"error": str(e)}
                if not sc.get("error"):
                    on = bool((sc.get("current") or {}).get("connected"))
                    break
            if on is None:          # 두 번 다 못 읽음: 모르면 막지 않음 (정말 끊겼으면 Gemini가 곧 실패하고 규칙이 답함)
                return {"state": "ok", "text": NET_KO["ok"], "unknown": True}
        if on and loss is not None and loss >= 0.99:     # 한 번 응답이 없던 것만으로 '고장'이라 하지 않게 한 번 더 잼 (11/27 시험)
            try:
                loss = self.net.probe(count=5).get("loss")
            except Exception:
                pass
        if on:
            st = "no_answer" if loss is not None and loss >= 0.99 else "ok"
            if st == "ok" and hasattr(self.net, "internet_ok"):     # 학교 로그인 만료: 공유기는 되는데 인터넷만 안 됨 (11/27)
                now = time.monotonic()
                if getattr(self, "_inet_at", 0.0) and now - self._inet_at <= NET_CHECK_SEC and max_age > 0:
                    ok = self._inet_ok
                else:
                    try:
                        ok = bool(self.net.internet_ok())
                    except Exception:
                        ok = True
                    self._inet_ok, self._inet_at = ok, now
                if not ok:
                    st = "no_internet"
        else:
            r = self.net.radio() if hasattr(self.net, "radio") else None
            st = "wifi_off" if r == "Off" else ("wifi_hw_off" if r == "Disabled" else "disconnected")
        if st == "ok":
            self._asked_off = False
        return {"state": st, "text": NET_KO[st]}

    def guard_offline(self, task, room_id) -> dict:
        """지키는 중 끊김 (실행기가 부름): 와이파이가 꺼졌으면 대화에 한 번 묻고(켜기는 PC 설정이라 승인 필요,
        일부러 껐을 수도 있음), 켜져 있는데 연결만 끊겼으면 지키는 작업이 바로 다시 연결"""
        ns = self.net_state(max_age=0)
        st = ns["state"]
        if st in ("wifi_off", "wifi_hw_off"):
            if not self._asked_off:
                self._asked_off = True
                room = self.db.room(room_id)["name"] if room_id and self.db.room(room_id) else None
                r = offline_reply("와이파이 연결", st, room)
                with self._busy:
                    if r["action"] == "plan":
                        self._start_plan(planlib.validate(r["plan"], [x["name"] for x in self.db.rooms()]),
                                         "와이파이가 꺼졌어요. 다시 켜고 가장 알맞은 공유기에 연결할까요?", {"source": "rule"})
                    else:
                        self.say(r["reply"], {"source": "rule"})
            return {"handled": True}
        if st == "disconnected":
            r = self.brain.connect_best(room_id, task.plan.get("goal", "stable"), explore=False, task_id=task.id)
            return {"handled": True, "ok": r.get("ok"), "text": "연결이 끊겨서 다시 연결했어요: " + r["text"]
                    if r.get("ok") else "연결이 끊겨서 다시 연결해 봤지만 안 됐어요: " + r["text"]}
        return {"handled": False}

    def _guard_mark(self, task, edge: str) -> None:
        """연결 유지 시작·끝을 실시간 그래프 사건으로 (11/30): 그래프에 점선과 '연결 유지 시작/끝' 꼬리표"""
        now = self.clock.now()
        self._live_events.append({"t": now.strftime("%H:%M:%S"), "kind": f"guard_{edge}", "by": None,
                                  "text": "연결 유지를 시작했어요" if edge == "start" else "연결 유지를 마쳤어요"})

    def _live_change(self, now, b: str | None, name: str | None) -> dict:
        """공유기가 바뀐 순간: 넷닥이 옮겼는지, Windows가 옮겼는지, 끊겼는지"""
        before = self.brain.ap_name(self._live_bssid, short=True) if self._live_bssid else None
        recent = [e for e in self.db.events(now - timedelta(seconds=30)) if e["kind"] in ("connect", "move")]
        by = "넷닥" if b and any(e["bssid"] == b for e in recent) else "Windows"
        if not b:
            text = f"{before} 연결이 끊겼어요"
        elif not before:
            text = f"{name}에 다시 붙었어요"
        else:
            text = f"{'넷닥이' if by == '넷닥' else 'Windows가'} {before} → {name}로 옮겼어요"
        return {"t": now.strftime("%H:%M:%S"), "kind": "drop" if not b else "move", "by": by if b else None,
                "text": text, "to": name if b else None}       # to: 그래프 꼬리표용 (11/30: '다시 붙었어요'는 → 가 없어 이름이 빠졌음)

    # ---------------------------------------------------------------- 화면
    def status(self) -> dict:
        cur = self.net.current()
        here = self._here_name()
        out = {"current": cur, "here": here, "pinned": bool(self.brain.pinned_by),
               "guarding": bool(self.brain.guard_owner), "sim": bool(getattr(self.net, "sim", False)),
               "now": self.clock.now().isoformat(timespec="seconds"), "ai": self._ai_state(), "need_place": self.need_place}
        if getattr(self.net, "sim", False):
            out["sim_state"] = self.net.state()
        return out

    def _ai_state(self) -> str:
        from .agent import external_ready, local_ready
        llm = self.agent.llm
        if not llm:
            return "rule"
        last = self._live[-1] if self._live else None       # 와이파이가 끊겨 있으면 Gemini를 못 씀 (11/27: 알약이 'API'로 남던 것)
        offline = bool(last) and not last.get("on") and time.monotonic() - self._live_mono <= NET_MAX_AGE * 3
        if external_ready(llm) and not offline:
            return "gemini" if getattr(llm, "_skip_reason", None) else "ai"
        user_local = not getattr(llm, "settings", {}).get("external", True)
        if not offline and not user_local:      # 연결돼 있으면 로컬 AI를 쓰지 않음 (11/27): Gemini가 안 되면 규칙
            return "rule"
        return "local" if local_ready(llm) else "rule"

