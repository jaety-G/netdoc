"""작업 실행기. 검사를 통과한 작업 계획(assist/plan.py)을 백그라운드에서 실행한다.

  기다리기 → 단계 실행(연결·측정·알림·지키기…) → 끝나면 보고 → (반복이면 다시 기다리기)
- 여러 작업을 동시에, 하나씩 취소
- 연결을 지키는 작업(guard)은 한 번에 하나: 그동안 다른 작업은 연결을 바꾸지 않는다
- 지키는 동안 공유기를 옮기는 건 정말 나쁠 때만 (옮기는 순간 1~3초 끊김): 두 번 연속 나쁨 + 더 나은 후보 + 2분에 한 번 + 최대 횟수
- 바꿔도 나쁘면 학교 회선 문제로 보고 더 옮기지 않는다
- 넷닥이 꺼졌다 켜지면 남은 작업을 이어서 (시각을 30분 넘게 놓친 작업은 알리고 끝냄)
"""
from __future__ import annotations

import statistics
import time
import threading
import uuid
from datetime import datetime, timedelta
from typing import Callable

from . import plan as planlib
from . import quality

POLL_SEC = 15           # 시작 조건 확인 간격
SCAN_POLL_SEC = 30      # 강의실 공유기가 보이는지 (스캔 약 4초)
GUARD_SEC = 10          # 지키는 동안 재는 간격 (한 번 약 2초)
MOVE_COOLDOWN_SEC = 120
WAKE_GAP_SEC = 120      # 지키는 중 측정 사이가 이보다 길면 노트북이 잠들었다 깨어난 것으로 봄
LATE_GRACE_MIN = 30
LEARN_EVERY = 6         # 지키는 동안 측정 이만큼마다 학습 (가중 0.5)
ADVISE_MAX_WAITS = 2    # 연결이 나쁜 동안 AI의 '기다리자'를 따르는 횟수 (한 번에 60초 기다림, 넘으면 규칙이 정함)


class Task:
    def __init__(self, plan: dict, task_id: str | None = None, created_at: str | None = None):
        self.id = task_id or uuid.uuid4().hex[:8]
        self.plan = plan
        self.status = "waiting"
        self.log: list[dict] = []
        self.created_at = created_at
        self.cancel_ev = threading.Event()
        self.summary = ""
        self.thread: threading.Thread | None = None
        self.stats: dict = {}

    def view(self) -> dict:
        stats_copy = {}
        for k, v in list(self.stats.items()):
            if isinstance(v, dict):
                d = dict(v)
                if "rtts" in d:
                    d["rtts"] = list(d["rtts"][-60:])
                if "losses" in d:
                    d["losses"] = list(d["losses"][-60:])
                if "recent" in d:
                    d["recent"] = list(d["recent"])
                stats_copy[k] = d
            else:
                stats_copy[k] = v
        return {"id": self.id, "status": self.status, "title": self.plan.get("title"),
                "text": planlib.describe(self.plan), "plan": self.plan, "summary": self.summary,
                "log": list(self.log[-12:]), "created_at": self.created_at, "stats": stats_copy}


class Runner:
    def __init__(self, brain, db, clock, *, notify: Callable[[Task, str, str], None],
                 hooks: dict[str, Callable[[], str]] | None = None, advisor: Callable[[dict], dict | None] | None = None,
                 poll_sec: float = POLL_SEC, guard_sec: float = GUARD_SEC):
        self.brain, self.db, self.clock = brain, db, clock
        self.notify_cb = notify
        self.hooks = hooks or {}
        self.advisor = advisor
        self.poll_sec, self.guard_sec = poll_sec, guard_sec
        self.tasks: dict[str, Task] = {}
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- 바깥에서
    def submit(self, plan: dict, task_id: str | None = None, resumed: bool = False,
               created_at: str | None = None, start: bool = True) -> Task:
        t = Task(plan, task_id, created_at or self.clock.now().isoformat(timespec="seconds"))
        with self._lock:
            self.tasks[t.id] = t
        if resumed:
            self._log(t, "넷닥을 다시 켜서 이어서 해요")
        self._save(t)
        if start:
            t.thread = threading.Thread(target=self._run, args=(t,), name=f"task-{t.id}", daemon=True)
            t.thread.start()
        return t

    def cancel(self, task_id: str) -> bool:
        with self._lock:
            t = self.tasks.get(task_id)
        if not t or t.status not in ("waiting", "running"):
            return False
        t.cancel_ev.set()
        return True

    def active(self) -> list[Task]:
        with self._lock:
            snap = list(self.tasks.values())
        return [t for t in snap if t.status in ("waiting", "running")]

    def views(self) -> list[dict]:
        with self._lock:
            snap = list(self.tasks.values())
        return [t.view() for t in sorted(snap, key=lambda x: x.created_at or "", reverse=True)][:20]

    def join(self, timeout: float = 5.0) -> None:
        with self._lock:
            snap = list(self.tasks.values())
        for t in snap:
            if t.thread:
                t.thread.join(timeout)

    # ---------------------------------------------------------------- 기록
    def _log(self, t: Task, text: str, kind: str = "log", tell: bool = False) -> None:
        t.log.append({"t": self.clock.now().strftime("%H:%M"), "text": text, "kind": kind})
        if tell:
            try:
                self.notify_cb(t, text, kind)
            except Exception:
                pass

    def _save(self, t: Task) -> None:
        try:
            self.db.save_task({"id": t.id, "created_at": t.created_at, "status": t.status, "plan": t.plan,
                               "summary": t.summary, "log": t.log[-40:]}, self.clock.now())
        except Exception:
            pass

    def _set(self, t: Task, status: str) -> None:
        t.status = status
        self._save(t)

    # ---------------------------------------------------------------- 실행
    def _room_id(self, t: Task) -> int | None:
        name = t.plan.get("room")
        if name:
            r = self.db.room_by_name(name) or self.db.add_room(name, self.clock.now())
            return r["id"]
        return self.brain.here()

    def _run(self, t: Task) -> None:
        try:
            first = True
            while True:
                fired = self._wait(t, first)
                first = False
                if fired is None:            # 취소
                    break
                if fired is False:           # 기다렸지만 오지 않음
                    self._set(t, "expired")
                    return
                self._set(t, "running")
                room_id = self._room_id(t)
                if room_id:
                    self.brain.set_room(room_id)
                    if self.brain.room_mismatch(room_id):
                        r = self.db.room(room_id) or {}
                        self._log(t, f"지금 보이는 공유기가 {r.get('name', '이 강의실')} 기록과 하나도 겹치지 않아요. 다른 곳이라면 "
                                     "강의실 버튼에서 지금 강의실을 고르거나 + 로 추가해 주세요. 그동안은 이 강의실 기록에 넣지 않아요",
                                  "warn", tell=True)
                for s in t.plan["steps"]:
                    if t.cancel_ev.is_set():
                        break
                    self._step(t, s, room_id)
                if t.cancel_ev.is_set() or not t.plan["when"].get("repeat"):
                    break
                self._log(t, "다음에도 같은 조건이면 다시 할게요", tell=True)
                self._set(t, "waiting")
            if t.cancel_ev.is_set():
                self._cleanup(t)
                t.summary = t.summary or "취소했어요"
                self._log(t, "취소했어요", "done", tell=True)
                self._set(t, "cancelled")
            else:
                t.summary = t.summary or "다 했어요"
                self._set(t, "done")
        except Exception as e:                 # 실행기 오류가 넷닥 전체를 멈추지 않게
            self._cleanup(t)
            t.summary = f"하다가 문제가 생겼어요: {type(e).__name__}"
            self._log(t, t.summary, "warn", tell=True)
            self._set(t, "failed")

    def _cleanup(self, t: Task) -> None:
        if self.brain.guard_owner == t.id:
            self.brain.guard_owner = None
        if self.brain.pinned_by == t.id and not t.plan.get("keep_pin"):
            try:
                self.brain.release(t.id)
            except Exception:
                pass

    # 시작 조건 -------------------------------------------------------
    def _wait(self, t: Task, first: bool) -> bool | None:
        """True: 시작, False: 너무 오래 기다림/시각을 놓침, None: 취소"""
        w = t.plan["when"]
        typ = w["type"]
        now = self.clock.now()
        if typ == "now":
            return None if t.cancel_ev.is_set() else True
        deadline = now + timedelta(minutes=int(w.get("max_wait_min") or 180))
        if typ in ("after", "at"):
            at = datetime.fromisoformat(w["at_ts"])
            if now > at + timedelta(minutes=LATE_GRACE_MIN):
                t.summary = f"{at.strftime('%H:%M')}에 하기로 했는데 넷닥이 꺼져 있어서 놓쳤어요"
                self._log(t, t.summary, "warn", tell=True)
                return False
            while self.clock.now() < at:
                left = (at - self.clock.now()).total_seconds()
                if self.clock.sleep(min(self.poll_sec, max(0.5, left)), t.cancel_ev):
                    return None
            return True
        if typ == "room_visible":
            room = self.db.room_by_name(t.plan["room"]) if t.plan.get("room") else None
            known = self.db.room_bssids(room["id"]) if room else set()
            if not known:
                t.summary = f"{t.plan.get('room')} 공유기 기록이 아직 없어 도착을 알아볼 수 없어요. 도착하면 강의실 버튼을 눌러 주세요"
                self._log(t, t.summary, "warn", tell=True)
                return False
            while self.clock.now() < deadline:
                scan = self.brain.net.scan()
                if any(a["bssid"] in known and a["quality"] >= 40 for a in scan["aps"]):
                    self._log(t, f"{t.plan['room']} 공유기가 보여요")
                    return True
                if self.clock.sleep(SCAN_POLL_SEC if self.poll_sec >= POLL_SEC else self.poll_sec, t.cancel_ev):
                    return None
            t.summary = f"{t.plan['room']} 공유기가 {w.get('max_wait_min')}분 동안 안 보여서 그만 기다려요"
            self._log(t, t.summary, "warn", tell=True)
            return False
        if typ == "app_start":
            names = planlib.APPS[w["app"]]
            was = None
            while self.clock.now() < deadline or w.get("repeat"):
                run = bool(self.brain.net.activity(names).get("running"))
                # 처음엔 이미 켜져 있어도 시작, 반복할 때는 한 번 꺼졌다가 다시 켜져야 시작
                if run and ((first and was is None) or was is False):
                    self._log(t, f"{planlib.APP_SUBJ[w['app']]} 켜졌어요")
                    return True
                was = run
                if self.clock.sleep(self.poll_sec, t.cancel_ev):
                    return None
            t.summary = f"{planlib.APP_SUBJ[w['app']]} 켜지지 않아 그만 기다려요"
            self._log(t, t.summary, "warn", tell=True)
            return False
        if typ == "quality_bad":
            streak = 0
            while self.clock.now() < deadline or w.get("repeat"):
                m = self.brain.measure(self._room_id(t), t.id)
                streak = streak + 1 if quality.is_bad(m["q"], t.plan["goal"], t.plan.get("strict")) else 0
                if streak >= 2:
                    self._log(t, f"연결이 나빠졌어요: {quality.text(m['q'])}")
                    return True
                if self.clock.sleep(self.poll_sec, t.cancel_ev):
                    return None
            return False
        return False

    # 단계 ------------------------------------------------------------
    def _step(self, t: Task, s: dict, room_id) -> None:
        d = s["do"]
        p = t.plan
        if d == "connect_best":
            r = self.brain.connect_best(room_id, p["goal"], explore=not p.get("strict"), task_id=t.id,
                                        cancel=t.cancel_ev, strict=p.get("strict"),
                                        by_user=(p.get("when") or {}).get("type") == "now")
            t.stats["connect"] = {"ok": r.get("ok"), "bssid": (r.get("ap") or {}).get("bssid")}
            self._log(t, r["text"], "step", tell=True)
        elif d == "connect":
            r = self.brain.connect_bssid(s["bssid"], room_id, t.id)
            self._log(t, r["text"], "step", tell=True)
        elif d == "wifi_on":
            self._log(t, self.brain.wifi_on(t.id)["text"], "step", tell=True)
        elif d == "pin":
            self._log(t, self.brain.pin(t.id, room_id)["text"], "step", tell=True)
        elif d == "release":
            self._log(t, self.brain.release(t.id, room_id, force=True)["text"], "step", tell=True)
        elif d == "measure":
            m = self.brain.measure(room_id, t.id, speed=s.get("speed"), learn_weight=0.5 if room_id else 0,
                                   goal=p["goal"])
            txt = "지금 연결: " + quality.text(m["q"]) + (f", 속도 {m['down']:.0f}Mbps" if m.get("down") else "")
            self._log(t, txt, "step", tell=True)
        elif d == "notify":
            self._log(t, s["text"], "notify", tell=True)
        elif d == "guard":
            self._guard(t, room_id)
        elif d == "faster":
            r = self.brain.faster(room_id, t.id, cancel=t.cancel_ev)
            t.stats["faster"] = {"improved": r.get("improved"), "down": r.get("down")}
            self._log(t, r["text"], "step" if r.get("improved") else "offer", tell=True)
        elif d in ("repair", "speedup"):
            fn = self.hooks.get(d)
            txt = fn() if fn else "이 기능은 지금 쓸 수 없어요"
            self._log(t, txt, "step", tell=True)
        elif d == "report":
            t.summary = self._report(t)
            self._log(t, t.summary, "done", tell=True)

    # 지키기 ----------------------------------------------------------
    def _end_at(self, t: Task) -> datetime:
        u = t.plan.get("until") or {"type": "minutes", "minutes": 60}
        now = self.clock.now()
        cap = now + timedelta(minutes=planlib.MAX_MINUTES)
        if u["type"] == "minutes":
            return now + timedelta(minutes=u["minutes"])
        return cap

    def _guard(self, t: Task, room_id) -> None:
        p = t.plan
        goal, strict = p["goal"], bool(p.get("strict"))
        u = p.get("until") or {"type": "minutes", "minutes": 60}
        with self._lock:
            old_id = self.brain.guard_owner
            old = self.tasks.get(old_id) if old_id and old_id != t.id else None
        if old and old.status in ("waiting", "running"):     # 새로 부탁한 지키기가 앞의 것을 대신함 (11/27 시험: 새 부탁이 무시됨)
            self._log(t, "앞에서 연결을 유지하던 작업은 멈추고, 새로 부탁한 대로 유지할게요", "step", tell=True)
            old.cancel_ev.set()
            for _ in range(150):
                if self.brain.guard_owner != old.id or t.cancel_ev.is_set():
                    break
                time.sleep(0.1)
            if t.cancel_ev.is_set():
                return
        with self._lock:
            # 이전 작업에 취소 신호를 보냈는데 15초 넘게 안 끝나더라도 새 작업이 소유권을 넘겨받아 둘 다 꺼지지 않게 함
            if self.brain.guard_owner and self.brain.guard_owner != t.id and not (old and old.cancel_ev.is_set()):
                self._log(t, "다른 작업이 이미 연결을 유지하고 있어서 이 작업은 따로 유지하지 않아요", "warn", tell=True)
                return
            self.brain.guard_owner = t.id
        end = self._end_at(t)
        names = planlib.APPS.get(u.get("app") or "", [])
        st = {"samples": 0, "bad": 0, "drops": 0, "moves": 0, "rtts": [], "losses": [], "since": self.clock.now()}
        t.stats["guard"] = st
        if strict and self.brain.pinned_by != t.id:
            cur = self.brain.net.current()
            if cur.get("connected"):     # '절대'면 Windows가 멋대로 옮기지 않게 고정 (시작할 때 1~2초 다시 연결)
                self.brain.pin(t.id, room_id)
        self._log(t, f"{end.strftime('%H:%M')}까지 연결을 유지할게요" if u["type"] == "minutes"
                  else "연결을 유지할게요", "step", tell=True)
        self._guard_mark(t, "start")
        bad_streak, last_move, was_drop, told_stuck, told_limit = 0, None, False, None, False
        idle, seen_dl, last_rx = 0, False, None
        window = []
        errs = 0
        prev_now, home_ssid, away = None, None, False
        try:
            while not t.cancel_ev.is_set():
                now = self.clock.now()
                if now >= end:
                    break
                gap = (now - prev_now).total_seconds() if prev_now else 0.0
                prev_now = now
                if gap > max(WAKE_GAP_SEC, self.guard_sec * 6):    # 노트북이 잠들었다 깨어남: 다시 붙는 동안을 끊김으로 세지 않음 (11/27)
                    self._log(t, "노트북이 잠들었다 깨어났어요. 와이파이가 다시 붙을 때까지 잠깐 기다렸다 이어서 유지할게요", "step", tell=True)
                    bad_streak, was_drop = 0, True
                    if self.clock.sleep(self.guard_sec, t.cancel_ev):
                        break
                    continue
                if u["type"] == "app_exit":
                    if not self.brain.net.activity(names).get("running"):
                        idle += 1
                        if idle >= 2:
                            self._log(t, f"{planlib.APP_SUBJ.get(u.get('app'), '프로그램이')} 꺼져서 연결 유지를 마쳤어요")
                            break
                    else:
                        idle = 0
                if u["type"] == "download_done":
                    a = self.brain.net.activity([])
                    rx = a.get("rx_bytes")
                    if rx is not None and last_rx is not None:
                        rate = (rx - last_rx[0]) * 8 / 1e6 / max(1.0, (now - last_rx[1]).total_seconds())
                        if rate > 2:
                            seen_dl, idle = True, 0
                        elif rate < 0.5:
                            idle += 1
                        if (seen_dl and idle >= 3) or (not seen_dl and (now - st["since"]).total_seconds() > 300):
                            self._log(t, "다운로드가 끝나서 연결 유지를 마쳤어요" if seen_dl else "받는 중인 다운로드가 안 보여 마쳐요")
                            break
                    last_rx = (rx, now) if rx is not None else last_rx
                try:
                    m = self.brain.measure(room_id, t.id)
                    errs = 0
                except Exception as e:     # 한 번 읽기 실패로 1시간 지키기가 통째로 멈추지 않게 (11/27 실사용 시험)
                    errs += 1
                    if errs == 1:
                        self._log(t, f"연결 정보를 잠깐 읽지 못했어요 ({type(e).__name__}). 계속 지켜볼게요", "warn")
                    if errs >= 5:
                        raise
                    if self.clock.sleep(self.guard_sec, t.cancel_ev):
                        break
                    continue
                q = m["q"]
                ssid = (m.get("ap") or {}).get("ssid")
                if ssid and q.get("connected"):
                    home_ssid = home_ssid or ssid
                    if ssid != home_ssid:     # 학생이 다른 와이파이(핫스팟 등)로 바꿈: 되돌리며 다투지 않고 잠시 멈춤. 이름은 기록하지 않음 (개인정보)
                        if not away:
                            self._log(t, "유지하던 와이파이가 아닌 다른 와이파이에 연결돼 있어서 연결 유지를 잠시 멈춰요. "
                                         "돌아오면 다시 유지할게요. 바로 돌아가려면 '연결해 줘'라고 말해 주세요", "warn", tell=True)
                            away = True
                        bad_streak = 0
                        if self.clock.sleep(self.guard_sec, t.cancel_ev):
                            break
                        continue
                    if away:
                        self._log(t, "원래 와이파이로 돌아와서 이어서 유지할게요", "step", tell=True)
                        away = False
                st["samples"] += 1
                window.append((m["ap"], q))
                if q.get("rtt_ms") is not None:
                    st["rtts"].append(q["rtt_ms"])
                    if len(st["rtts"]) > 360:
                        del st["rtts"][:-360]
                st["losses"].append(q.get("loss", 1.0))
                if len(st["losses"]) > 360:
                    del st["losses"][:-360]
                st.setdefault("recent", []).append(quality.reward(q, goal))
                st["recent"] = st["recent"][-3:]
                drop = m["state"] == "끊김"
                if drop and not was_drop:
                    st["drops"] += 1
                    self.db.add_event(now, "drop", room_id, m["ap"].get("bssid"), {}, t.id)
                was_drop = drop
                if drop and self.hooks.get("offline"):   # 와이파이 꺼짐이면 한 번 묻고, 연결만 끊겼으면 다시 연결 (11/27)
                    h = self.hooks["offline"](t, room_id) or {}
                    if h.get("text"):
                        self._log(t, h["text"], "warn" if not h.get("ok") else "step", tell=True)
                    if h.get("handled"):
                        bad_streak = 0
                        if self.clock.sleep(self.guard_sec, t.cancel_ev):
                            break
                        continue
                bad = quality.is_bad(q, goal, strict)
                st["bad"] += int(bad)
                bad_streak = bad_streak + 1 if bad else 0
                if not bad:
                    st["ai_waits"] = 0          # 연결이 좋아지면 AI '기다리자' 횟수를 처음부터
                if len(window) >= LEARN_EVERY:
                    ap, _ = window[-1]
                    if ap.get("bssid"):
                        qs = [x[1] for x in window if x[0].get("bssid") == ap["bssid"]]
                        avg = {"connected": True, "loss": sum(x.get("loss", 1) for x in qs) / len(qs),
                               "rtt_ms": statistics.median([x["rtt_ms"] for x in qs if x.get("rtt_ms") is not None] or [999]),
                               "jitter_ms": statistics.median([x.get("jitter_ms") or 0 for x in qs])}
                        self.brain.learn(room_id, ap, avg, goal, None, 0.5, "guard")
                    window = []
                if bad_streak >= 2:
                    try:
                        told_stuck, told_limit, moved = self._maybe_move(t, room_id, q, st, last_move, told_stuck,
                                                                         told_limit)
                    except Exception as e:
                        self._log(t, f"다른 공유기로 옮기다 문제가 생겨 이번엔 그대로 둬요 ({type(e).__name__})", "warn")
                        moved = False
                    if moved:
                        last_move, bad_streak = self.clock.now(), 0
                if self.clock.sleep(self.guard_sec, t.cancel_ev):
                    break
        finally:
            with self._lock:
                if self.brain.guard_owner == t.id:
                    self.brain.guard_owner = None
            self._guard_mark(t, "end")
        if self.brain.pinned_by == t.id and not p.get("keep_pin") and not t.cancel_ev.is_set():
            self.brain.release(t.id, room_id)
        if not t.cancel_ev.is_set():
            t.summary = self._report(t)
            self._log(t, t.summary, "done", tell=True)

    def _guard_mark(self, t: Task, edge: str) -> None:
        """연결 유지 시작·끝을 화면 그래프에 점선으로 (11/30, service가 hooks['guard_mark']로 받음)"""
        fn = self.hooks.get("guard_mark")
        if fn:
            try:
                fn(t, edge)
            except Exception:
                pass

    def _maybe_move(self, t: Task, room_id, q: dict, st: dict, last_move, told_stuck, told_limit):
        p = t.plan
        now = self.clock.now()
        if st.get("stuck"):            # 옮겨 봐도 나빴음 → 학교 쪽 문제로 보고 더 옮기지 않음
            return told_stuck, True, False
        if p.get("max_moves") is not None and st["moves"] >= p["max_moves"]:
            if not told_limit:
                self._log(t, f"연결이 나쁜데 옮기기를 {st['moves']}번 다 써서 그대로 둬요", "warn", tell=True)
            return told_stuck, True, False
        if last_move and (now - last_move).total_seconds() < MOVE_COOLDOWN_SEC:
            return told_stuck, told_limit, False
        if st.get("hold_until") and now < st["hold_until"] and quality.state(q) != "끊김":
            return told_stuck, told_limit, False       # 방금 '기다리자'고 정함
        ranked, scan = self.brain.rank(room_id, p["goal"], explore=False)
        cur = scan["current"]
        mine = next((a for a in ranked if a["bssid"] == cur.get("bssid")), None)
        alts = [a for a in ranked if a["bssid"] != cur.get("bssid") and a["quality"] >= 35]
        # 지금 공유기는 기록 평균과 방금 잰 값 중 낮은 쪽으로 (기록은 좋았어도 지금 나쁘면 지금이 중요)
        recent = st.get("recent") or []
        cur_mean = min(mine["mean"] if mine else 0.0, sum(recent) / len(recent) if recent else 1.0)
        alt = alts[0] if alts else None
        def named(a):        # AI에게는 공유기 주소 대신 이름만 (11/25)
            return None if not a else {"name": self.brain.ap_name(a.get("bssid"), a.get("band"), a.get("label")),
                                       "quality": a.get("quality"), "mean": a.get("mean")}
        situation = {"now": quality.text(q), "current": named(cur), "current_mean": cur_mean,
                     "alternative": named(alt), "moves": st["moves"], "max_moves": p.get("max_moves"),
                     "strict": p.get("strict"), "goal": p["goal"]}
        decision = None
        down = quality.state(q) == "끊김"
        # AI에게 묻는 건 옮길지 애매할 때만 (12/1): 끊김이면 규칙도 '옮김'이라 기다릴 이유가 없고,
        # AI가 '기다리자'를 ADVISE_MAX_WAITS번 했는데도 계속 나쁘면 규칙이 정함 (AI가 틀려도 규칙으로 동작)
        if self.advisor and alt and not down and st.get("ai_waits", 0) < ADVISE_MAX_WAITS:
            try:
                decision = self.advisor(situation)
            except Exception:
                decision = None
        if decision is None:       # 규칙: 후보가 있고 기록상 크게 나쁘지 않거나, 지금이 끊김이면 옮김
            go = bool(alt) and (alt["mean"] >= cur_mean or down)
            decision = {"move": go, "why": "규칙"}
        if not decision.get("move"):
            if decision.get("why") != "규칙":
                st["ai_waits"] = st.get("ai_waits", 0) + 1
            st["hold_until"] = now + timedelta(seconds=60)
            if told_stuck is None or (now - told_stuck).total_seconds() > 600:
                why = decision.get("why") if decision.get("why") not in (None, "규칙") else (
                    "옮길 만한 다른 공유기가 없어요" if not alt else "다른 공유기 기록이 더 나빠요")
                self._log(t, f"연결이 나빠요({quality.text(q)}). {why}. 그대로 지켜볼게요", "warn", tell=True)
                told_stuck = now
            return told_stuck, told_limit, False
        with self.brain.lock:
            r = self.brain.net.connect(alt["bssid"], alt.get("profile") or alt.get("ssid"))
            if r["ok"]:
                self.brain.pinned_by = t.id
        st["moves"] += 1
        st["ai_waits"] = 0
        self.db.add_event(now, "move", room_id, alt["bssid"], {"from": cur.get("bssid"), "why": decision.get("why")},
                          t.id)
        if not r["ok"]:
            self._log(t, "다른 공유기로 옮기지 못했어요", "warn", tell=True)
            return told_stuck, told_limit, True
        self.clock.sleep(2.0, t.cancel_ev)
        q2 = self.brain.probe_after_connect(True, t.cancel_ev)
        self.brain.learn(room_id, alt, q2, p["goal"], None, 1.0, "guard_move")
        if quality.is_bad(q2, p["goal"], p.get("strict")):
            self._log(t, f"옮겼는데도 나빠요({quality.text(q2)}). 학교 회선 쪽 문제로 보여 더 옮기지 않을게요", "warn",
                      tell=True)
            st["stuck"] = True
            return now, True, True
        name = self.brain.ap_name(alt["bssid"], alt.get("band"), alt.get("label"))
        self._log(t, f"연결이 나빠져서 {name}로 옮겼어요. {quality.text(q2)}", "step", tell=True)
        return told_stuck, told_limit, True

    def _report(self, t: Task) -> str:
        g = t.stats.get("guard")
        if not g:
            c = t.stats.get("connect")
            return "다 했어요" if not c else ("연결을 마쳤어요" if c.get("ok") else "연결하지 못했어요")
        mins = max(1, int((self.clock.now() - g["since"]).total_seconds() // 60))
        good = g["samples"] - g["bad"]
        rtt = f", 지연 중앙값 {statistics.median(g['rtts']):.0f}ms" if g["rtts"] else ""
        loss = sum(g["losses"]) / len(g["losses"]) * 100 if g["losses"] else 0
        return (f"{mins}분 동안 연결을 유지했어요. 끊김 {g['drops']}번, 옮김 {g['moves']}번, "
                f"측정 {g['samples']}번 중 괜찮음 {good}번{rtt}, 평균 손실 {loss:.0f}%")
