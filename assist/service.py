"""비서: 저장소·와이파이·밴딧·실행기·에이전트를 묶어 서버에 준다.

대화 한 번: 학생 말 저장 → 에이전트(생성형 AI, 안 되면 규칙) → 답이면 답, 계획이면 검사 → (오래 걸리거나 설정을
바꾸면 한 줄 확인) → 실행기 → 진행·결과가 대화에 계속 올라옴.
넷닥이 먼저 말 걸기: 시간표의 수업 10분쯤 전 "곧 리눅스 수업이에요. 아리관306호로 가세요?" (빠른 답 버튼)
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
from datetime import timedelta

from . import bandit, plan as planlib, quality, timetable
from .agent import Agent, quick_parse
from .brain import Brain
from .clock import RealClock
from .db import AssistStore
from .runner import Runner

TICK_SEC = 30
NUDGE_BEFORE = (5, 12)         # 수업 시작 몇 분 전 사이에 먼저 묻기
BG_SAMPLE_MIN = 2              # 강의실에 있을 때 배경 측정 간격
RELEASE_QUALITY = 30           # 고정한 공유기 신호가 이보다 약하면 고정 풀기
LIVE_SEC = 2.0                 # 실시간 그림: 재는 간격 (화면이 보고 있을 때만, 공유기에 5번 응답 = 약 1초, 데이터 거의 안 씀)
LIVE_IDLE_SEC = 30             # 화면이 이만큼 안 물어보면 재기를 멈춤
LIVE_KEEP = 180                # 그림에 남기는 점 개수
YES = ("네", "응", "예", "좋아", "그래", "해 줘", "해줘", "ㅇㅇ", "ok", "오케이", "네, 해 주세요")
NO = ("아니", "아니요", "싫어", "됐어", "취소", "ㄴㄴ")


def ro(word: str) -> str:
    """'306호로', '도서관3층으로' (받침이 있으면 '으로', 없거나 ㄹ이면 '로')"""
    ch = (word or " ")[-1]
    if "가" <= ch <= "힣":
        jong = (ord(ch) - 0xAC00) % 28
        return "로" if jong in (0, 8) else "으로"
    return "으로" if ch in "036" else "로"


class Assistant:
    def __init__(self, store, llm=None, *, net=None, clock=None, hooks=None, rng=None, autostart: bool = True,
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
        self.pending: dict | None = None            # 넷닥이 방금 물어본 것 (수업 전 질문)
        self.confirms: dict[str, dict] = {}         # 확인을 기다리는 계획·시간표
        self.nudged: set = set()
        self.notices: list[dict] = []               # Windows 알림으로 보낼 것 (작업 표시줄 실행기가 가져감)
        self._stop = threading.Event()
        self._last_bg = None
        self._busy = threading.Lock()
        self.fix_job: str | None = None             # 대화로 시작한 고장 고치기·속도 개선 (server/orchestrator.py 작업)
        self._live = deque(maxlen=LIVE_KEEP)
        self._live_events = deque(maxlen=40)
        self._live_seen = 0.0
        self._live_thread: threading.Thread | None = None
        self._live_bssid: str | None = None
        self.db.prune(self.clock.now())
        self._resume()
        if autostart:
            threading.Thread(target=self._loop, name="assist-tick", daemon=True).start()

    # ---------------------------------------------------------------- 시작·끝
    def _resume(self) -> None:
        for t in self.db.tasks(("waiting", "running"), limit=20):
            self.runner.submit(t["plan"], task_id=t["id"], resumed=True, created_at=t["created_at"])

    def stop(self) -> None:
        self._stop.set()
        for t in self.runner.active():          # 넷닥을 끄면 고정을 풀어 둠 (작업은 다음에 켜면 이어서)
            t.cancel_ev.set()
        if self.brain.pinned_by:
            try:
                self.brain.release(force=True)
            except Exception:
                pass

    # ---------------------------------------------------------------- 대화
    def say(self, text: str, data: dict | None = None) -> int:
        return self.db.add_chat("assistant", text, self.clock.now(), data)

    def _task_note(self, task, text: str, kind: str) -> None:
        self.say(text, {"task": task.id, "kind": kind, "title": task.plan.get("title")})
        if kind in ("done", "warn"):
            self.notices.append({"title": "넷닥", "text": text, "t": self.clock.now().isoformat(timespec="seconds")})
            del self.notices[:-20]

    def messages(self, after: int = 0) -> list[dict]:
        return self.db.chat(after)

    def chat(self, text: str) -> list[dict]:
        """학생 말 하나 처리. 반환: 새로 생긴 메시지들 (학생 말 포함)"""
        text = (text or "").strip()[:500]
        if not text:
            return []
        first = self.db.add_chat("user", text, self.clock.now())
        with self._busy:
            self._handle(text)
        return self.db.chat(first - 1)

    def _handle(self, text: str) -> None:
        low = text.lower().strip(" .!?~")
        # 확인을 기다리는 계획이 있으면 네/아니요로 먼저
        if self.confirms:
            pid = next(reversed(self.confirms))
            if low in YES or low.startswith("네") and len(low) <= 8:
                self.confirm(pid, True)
                return
            if low in NO or low.startswith("아니") and len(low) <= 8:
                self.confirm(pid, False)
                return
        rooms = [r["name"] for r in self.db.rooms()]
        here = self._here_name()
        tasks = [t.view() for t in self.runner.active()]
        ctx = self.context()
        hist = "\n".join(f"{'학생' if m['role'] == 'user' else '넷닥'}: {m['text']}" for m in self.db.chat()[-7:-1])
        r = self.agent.respond(text, ctx, rooms=rooms, here=here, pending=self.pending, tasks=tasks, history=hist,
                               aps=self.ap_names())
        meta = {"source": r.get("source"), "model": r.get("model"), "ms": r.get("ms")}
        if r.get("invented"):
            meta["invented"] = r["invented"]
        a = r["action"]
        if a == "plan":
            try:
                p = planlib.validate(r["plan"], rooms) if r.get("source") == "rule" else r["plan"]
            except planlib.PlanError as e:
                self.say(f"그 부탁은 지금 만들 수 없어요 ({e}).", meta)
                return
            if not p.get("room") and self.pending and self.pending.get("room"):
                p["room"] = self.pending["room"]          # 방금 물어본 수업의 강의실
            self.pending = None
            self._start_plan(p, r.get("reply") or "", meta)
        elif a == "cancel":
            ok = self.runner.cancel(str(r.get("cancel_id") or ""))
            self.say(r.get("reply") if ok else "취소할 작업을 찾지 못했어요.", meta)
        elif a == "timetable":
            self.read_timetable(text, meta)
        else:
            if a in ("answer", "cannot") and r.get("source") == "rule" and any(w in text for w in ("왜", "어땠", "어때")):
                self.say(self.rule_answer(), meta)
                return
            self.say(r.get("reply") or "잘 모르겠어요.", meta | {"quick": r.get("quick") or []})

    def _start_plan(self, p: dict, reply: str, meta: dict) -> None:
        p = planlib.resolve(p, self.clock.now())
        line = planlib.describe(p)
        if p.get("strict") and "회선" not in reply:
            reply = (reply + " " if reply else "") + "학교 회선 자체가 끊기는 것까지는 막지 못해요."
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
        if c["kind"] == "timetable":
            self.save_timetable(c["entries"])
            return {"ok": True}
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
            # AI가 대역을 빼고 '2번 공유기'라고만 써도 알아듣게 (화면·문맥에는 대역을 붙인 이름만)
            self._names_cache = {self.brain.ap_name(a["bssid"], None, a.get("label")): a["bssid"] for a in aps} | shown
            self._names_shown = list(shown)
            self._names_at = now
        return self._names_cache

    def context(self) -> str:
        now = self.clock.now()
        cur = self.net.current()
        lines = [f"[지금] {now.strftime('%Y-%m-%d')}({timetable.DAYS[now.weekday()]}) {now.strftime('%H:%M')}"]
        recent = self.db.samples(now - timedelta(minutes=15))
        last = recent[-1] if recent else None
        if cur.get("connected"):
            lq = quality.text({"connected": bool(last["connected"]), "rtt_ms": last["rtt_ms"], "loss": last["loss"] or 0,
                               "jitter_ms": last["jitter_ms"]}) if last else "아직 안 잼"
            lines.append(f"[지금 연결] {cur.get('ssid')} {self.brain.ap_name(cur.get('bssid'), cur.get('band'))}, "
                         f"신호 {cur.get('quality')}%, 최근 품질 {lq}, 고정 {'함' if self.brain.pinned_by else '안 함'}")
        else:
            lines.append("[지금 연결] 와이파이 연결 안 됨")
        here = self._here_name()
        lines.append(f"[지금 강의실] {here or '모름'}")
        rooms = self.db.rooms()
        lines.append("[강의실] " + (", ".join(f"{r['name']}(기록 {r['obs']})" for r in rooms) or "없음"))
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
        rows = self.db.timetable()
        lines.append(f"[오늘 시간표] {timetable.today_text(rows, now) if rows else '시간표 없음'}")
        nxt, row = timetable.next_class(rows, now)
        if row:
            lines.append(f"[다음 수업] {nxt.strftime('%m/%d %H:%M')} {row['subject']} {row['room']}")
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
        lines.append("[최근 측정] " + self._sample_summary(now))
        if self.pending:
            lines.append(f"[방금 넷닥이 물어본 것] {self.pending.get('text')}")
        return "\n".join(lines)

    def _sample_summary(self, now) -> str:
        out = []
        for label, since, until in (("최근 1시간", now - timedelta(hours=1), now),
                                    ("오늘", now.replace(hour=0, minute=0, second=0), now),
                                    ("지난 7일", now - timedelta(days=7), now)):
            ss = self.db.samples(since)
            if not ss:
                continue
            drops = sum(1 for s in ss if not s["connected"])
            bad = sum(1 for s in ss if s["connected"] and quality.state(
                {"connected": True, "rtt_ms": s["rtt_ms"], "loss": s["loss"] or 0, "jitter_ms": s["jitter_ms"]}) == "나쁨")
            rtts = [s["rtt_ms"] for s in ss if s["rtt_ms"] is not None]
            downs = [s["down_mbps"] for s in ss if s["down_mbps"]]
            out.append(f"{label}: 측정 {len(ss)}번, 끊김 {drops}번, 나쁨 {bad}번"
                       + (f", 지연 중앙값 {statistics.median(rtts):.0f}ms" if rtts else "")
                       + (f", 속도 중앙값 {statistics.median(downs):.0f}Mbps" if downs else ""))
        return "; ".join(out) or "기록 없음"

    def rule_answer(self) -> str:
        """AI 없이 '왜 끊겼어? / 어땠어?'에 기록으로만 답"""
        now = self.clock.now()
        ev = [e for e in self.db.events(now - timedelta(hours=3)) if e["kind"] in ("drop", "move", "connect_fail")]
        head = self._sample_summary(now)
        if not ev:
            return f"최근 3시간 동안 넷닥이 본 끊김·옮김은 없어요. {head}"
        last = ev[-1]
        ko = {"drop": "끊김", "move": "옮김", "connect_fail": "연결 실패"}
        return (f"최근 3시간 사건 {len(ev)}번, 마지막은 {last['created_at'][11:16]} {ko[last['kind']]}"
                f"({self.brain.ap_name(last['bssid'])})예요. {head}. 자세한 원인은 AI가 켜지면 물어봐 주세요.")

    # ---------------------------------------------------------------- 강의실 버튼
    def rooms(self) -> list[dict]:
        here = self.brain.here()
        return [dict(r, here=r["id"] == here) for r in self.db.rooms()]

    def add_room(self, name: str) -> dict:
        return self.db.add_room(name, self.clock.now())

    def press_room(self, room_id: int, goal: str = "stable") -> dict:
        """강의실 버튼: 밴딧 1순위에 바로 연결 (뒤에서), 결과는 대화로"""
        r = self.db.room(room_id)
        if not r:
            raise KeyError(room_id)
        self.brain.set_room(room_id)
        self.pending = None
        p = planlib.validate({"room": r["name"], "goal": goal, "when": {"type": "now"},
                              "steps": [{"do": "connect_best"}], "title": f"{r['name']} 연결"})
        tid = uuid.uuid4().hex[:8]
        self.say(f"{r['name']}에서 가장 알맞은 공유기에 연결할게요.", {"task": tid, "kind": "start"})
        self.runner.submit(planlib.resolve(p, self.clock.now()), task_id=tid)
        return {"ok": True, "task": tid, "room": r}

    # ---------------------------------------------------------------- 시간표
    def read_timetable(self, text: str, meta: dict | None = None) -> dict:
        d = self.agent.read_timetable(text)
        rows = d["entries"]
        if not rows:
            self.say("시간표를 읽지 못했어요. '월 09:00-10:15 리눅스 아리관306호'처럼 한 줄에 한 수업으로 적어 주세요.",
                     meta or {})
            return d
        pid = uuid.uuid4().hex[:8]
        self.confirms[pid] = {"kind": "timetable", "entries": rows}
        self.say(f"시간표 {len(rows)}개를 읽었어요. 저장할까요?\n" + timetable.table_text(rows)
                 + (f"\n({d['note']})" if d.get("note") else ""),
                 (meta or {}) | {"confirm": pid, "quick": ["네, 해 주세요", "아니요"], "timetable": rows,
                                 "source": d.get("source")})
        return d | {"confirm": pid}

    def save_timetable(self, rows: list[dict]) -> None:
        rows = timetable.clean(rows)
        self.db.set_timetable(rows)
        for r in rows:
            if r.get("room"):
                self.db.add_room(r["room"], self.clock.now())
        self.say(f"시간표를 저장했어요. 수업 {NUDGE_BEFORE[1]}분쯤 전에 먼저 여쭤볼게요.")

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
        now = self.clock.now()
        self._nudge(now)
        self._watch_pin(now)
        self._background(now)

    def _nudge(self, now) -> None:
        rows = self.db.timetable()
        for s, e, r in timetable.occurrences(rows, now, days=0):
            mins = (s - now).total_seconds() / 60
            key = (s.isoformat(), r["subject"])
            if NUDGE_BEFORE[0] <= mins <= NUDGE_BEFORE[1] and key not in self.nudged:
                self.nudged.add(key)
                where = f"{r['room']}{ro(r['room'])} 가고 계세요?" if r.get("room") else "강의실로 가고 계세요?"
                text = f"곧 {r['subject']} 수업이에요 ({r['start']}). {where}"
                self.pending = {"room": r.get("room") or None, "subject": r["subject"], "start": r["start"], "text": text}
                self.say(text, {"kind": "nudge", "quick": ["도착했어", "5분 뒤 도착해", "오늘은 안 가"]})
                self.notices.append({"title": "넷닥", "text": text, "t": now.isoformat(timespec="seconds")})

    def _watch_pin(self, now) -> None:
        if not self.brain.pinned_by or self.brain.guard_owner or self.runner.active():
            return
        cur = self.net.current()
        why = None
        if not cur.get("connected"):
            why = "고정한 공유기와 연결이 끊겨서"
        elif int(cur.get("quality") or 0) < RELEASE_QUALITY:
            why = "고정한 공유기 신호가 약해져서"
        elif self.brain.room_at and self.brain.here() is None:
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
        if self._live_thread is None or not self._live_thread.is_alive():
            self._live_thread = threading.Thread(target=self._live_loop, name="assist-live", daemon=True)
            self._live_thread.start()
        pts = list(self._live)
        last = pts[-1] if pts else None
        act = self.runner.active()
        return {"points": pts, "events": list(self._live_events)[-12:], "now": last,
                "moving": bool(getattr(self, "_live_moving", False)),
                "here": self._here_name(), "pinned": bool(self.brain.pinned_by),
                "guarding": bool(self.brain.guard_owner), "tasks": [planlib.describe(t.plan) for t in act][:3],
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
        cur = self.net.current()
        q = self.net.probe(count=5) if cur.get("connected") else {"connected": False, "loss": 1.0}
        now = self.clock.now()
        b = cur.get("bssid") if cur.get("connected") else None
        name = self.brain.ap_name(b) if b else None         # 대역은 화면이 따로 보여 줌
        p = {"t": now.strftime("%H:%M:%S"), "on": bool(b), "ap": name, "band": cur.get("band"),
             "signal": cur.get("quality") if b else None, "rtt": q.get("rtt_ms"), "jitter": q.get("jitter_ms"),
             "loss": q.get("loss"), "state": quality.state(q) if b else "끊김"}
        if self._live and b != self._live_bssid:
            self._live_events.append(self._live_change(now, b, name))
        self._live_bssid = b
        self._live.append(p)
        return p

    def _live_change(self, now, b: str | None, name: str | None) -> dict:
        """공유기가 바뀐 순간: 넷닥이 옮겼는지, Windows가 옮겼는지, 끊겼는지"""
        before = self.brain.ap_name(self._live_bssid) if self._live_bssid else None
        recent = [e for e in self.db.events(now - timedelta(seconds=30)) if e["kind"] in ("connect", "move")]
        by = "넷닥" if b and any(e["bssid"] == b for e in recent) else "Windows"
        if not b:
            text = f"{before} 연결이 끊겼어요"
        elif not before:
            text = f"{name}에 다시 붙었어요"
        else:
            text = f"{'넷닥이' if by == '넷닥' else 'Windows가'} {before} → {name}로 옮겼어요"
        return {"t": now.strftime("%H:%M:%S"), "kind": "drop" if not b else "move", "by": by if b else None,
                "text": text}

    # ---------------------------------------------------------------- 화면
    def status(self) -> dict:
        cur = self.net.current()
        here = self._here_name()
        out = {"current": cur, "here": here, "pinned": bool(self.brain.pinned_by),
               "guarding": bool(self.brain.guard_owner), "sim": bool(getattr(self.net, "sim", False)),
               "now": self.clock.now().isoformat(timespec="seconds"), "ai": self._ai_state()}
        if getattr(self.net, "sim", False):
            out["sim_state"] = self.net.state()
        return out

    def _ai_state(self) -> str:
        from .agent import external_ready, local_ready
        llm = self.agent.llm
        if not llm:
            return "rule"
        if external_ready(llm):
            return "gemini" if getattr(llm, "_skip_reason", None) else "ai"
        return "local" if local_ready(llm) else "rule"

    def ranking(self, room_id: int, goal: str = "stable") -> dict:
        ranked, scan = self.brain.rank(room_id, goal, explore=False)
        return {"aps": [{k: a.get(k) for k in ("bssid", "ssid", "band", "quality", "mean", "raw", "current", "label")}
                        for a in ranked], "hidden": scan.get("hidden", 0)}
