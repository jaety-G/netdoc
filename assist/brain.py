"""공유기 고르기·연결·측정·학습을 한곳에서 (강의실 버튼과 작업 실행기가 같이 씀).

connect_best: 밴딧 1순위에 바로 연결 → 2초 재 보고 → 학습 → 나쁘면 다음 후보 (최대 max_tries).
              다른 공유기를 하나씩 다 재 보지 않는다 (예전 방식은 좋은 연결까지 83초, 11/12).
"""
from __future__ import annotations

import random
import threading
from datetime import timedelta

from . import bandit, quality

SETTLE_SEC = 3.0            # 연결을 바꾼 뒤 IP를 다시 받고 안정될 때까지
ROOM_TTL_H = 3              # 강의실 버튼을 누른 지 이만큼 지나면 '지금 강의실'을 잊음


class Brain:
    def __init__(self, net, db, clock, rng: random.Random | None = None):
        self.net, self.db, self.clock = net, db, clock
        self.rng = rng or random.Random()
        self.room_id: int | None = None
        self.room_at = None
        self.pinned_by: str | None = None       # 공유기를 고정한 작업 (None = 고정 안 함 / 강의실 버튼)
        self.guard_owner: str | None = None     # 지금 연결을 지키는 작업
        self.lock = threading.RLock()
        self._names: dict[str, int] = {}

    def ap_name(self, bssid: str | None, band: str | None = None, label: str | None = None) -> str:
        """사람이 부를 공유기 이름 (MAC 주소는 외우기 어려워서 화면·대화에 쓰지 않음, 11/25).
        공유기가 알린 이름이 있으면 그것, 없으면 처음 배운 순서의 번호 ('3번 공유기 (5GHz)')"""
        if label:
            return label
        b = str(bssid or "").lower()
        if not b:
            return "공유기"
        if b not in self._names:            # 번호는 DB에 저장 (assist/db.py ap_number), 여기는 다시 묻지 않으려는 기억
            self._names[b] = self.db.ap_number(b)
        return f"{self._names[b]}번 공유기" + (f" ({band})" if band else "")

    # 지금 강의실
    def set_room(self, room_id: int | None) -> None:
        self.room_id, self.room_at = room_id, self.clock.now()
        if room_id:
            self.db.touch_room(room_id, self.room_at)

    def here(self) -> int | None:
        if self.room_id and self.room_at and self.clock.now() - self.room_at > timedelta(hours=ROOM_TTL_H):
            self.room_id = None
        return self.room_id

    # 순위
    def rank(self, room_id: int | None, goal: str = "stable", explore: bool = True, scan: dict | None = None):
        scan = scan or self.net.scan()
        obs = self.db.obs(room_id) if room_id else []
        return bandit.rank(obs, scan["aps"], goal, self.clock.now(), self.rng, explore), scan

    def learn(self, room_id: int | None, ap: dict | None, q: dict, goal: str = "stable", down: float | None = None,
              weight: float = 1.0, source: str = "") -> float | None:
        if not room_id or not ap or not ap.get("bssid"):
            return None
        now = self.clock.now()
        g = "stable" if goal == "low_latency" else goal
        r = quality.reward(q, g, down)
        self.db.add_obs(room_id, ap["bssid"], ap.get("ssid") or "", g, r, bandit.period_of(now), now, weight, source,
                        down if g == "fast" and q.get("connected") else None)
        if g == "fast":         # 속도를 쟀으면 안정 점수도 같이 (같은 연결의 품질)
            self.db.add_obs(room_id, ap["bssid"], ap.get("ssid") or "", "stable", quality.reward(q, "stable"),
                            bandit.period_of(now), now, weight * 0.5, source)
        return r

    def measure(self, room_id: int | None = None, task_id: str | None = None, speed: bool = False,
                learn_weight: float = 0.0, goal: str = "stable") -> dict:
        cur = self.net.current()
        q = self.net.probe()
        down = self.net.speed(10) if speed and q.get("connected") else None
        ap = {"bssid": cur.get("bssid"), "ssid": cur.get("ssid"), "quality": cur.get("quality")}
        self.db.add_sample(self.clock.now(), room_id, ap if cur.get("connected") else None, q, down, task_id)
        if learn_weight and cur.get("connected"):
            self.learn(room_id, ap, q, goal, down, learn_weight, "measure")
        return {"q": q, "down": down, "ap": ap, "state": quality.state(q)}

    def _connect(self, ap: dict, room_id, task_id, why: str, fresh: bool = False) -> dict:
        r = self.net.connect(ap["bssid"], ap.get("profile") or ap.get("ssid"), fresh=fresh)
        self.db.add_event(self.clock.now(), "connect" if r["ok"] else "connect_fail", room_id, ap["bssid"],
                          {"why": why, "error": r.get("error"), "quality": ap.get("quality")}, task_id)
        return r

    def connect_best(self, room_id: int | None, goal: str = "stable", explore: bool = True,
                     task_id: str | None = None, max_tries: int = 2, cancel=None, strict: bool = False) -> dict:
        """밴딧 1순위에 연결하고 확인. 반환: {ok, ap, q, down, moved, tried, text}"""
        with self.lock:
            if self.guard_owner and self.guard_owner != task_id:
                return {"ok": False, "busy": True, "text": "다른 작업이 지금 연결을 지키는 중이라 바꾸지 않았어요"}
            ranked, scan = self.rank(room_id, goal, explore=explore and not strict)
            if not ranked:
                return {"ok": False, "text": "연결할 수 있는 학교 와이파이가 안 보여요", "tried": []}
            cur = scan["current"]
            tried = []
            for ap in ranked[:max(1, max_tries)]:
                if cancel is not None and cancel.is_set():
                    break
                moved = False
                if not (cur.get("connected") and cur.get("bssid") == ap["bssid"]):
                    r = self._connect(ap, room_id, task_id, "밴딧 " + bandit.why(ap, goal), fresh=True)
                    if not r["ok"]:
                        tried.append({"ap": ap, "ok": False, "error": r.get("error")})
                        continue
                    moved = True
                    self.pinned_by = task_id or "button"
                    if self.clock.sleep(SETTLE_SEC, cancel):
                        break
                q = self.net.probe()
                down = self.net.speed(10) if goal == "fast" and q.get("connected") else None
                self.db.add_sample(self.clock.now(), room_id, ap, q, down, task_id)
                self.learn(room_id, ap, q, goal, down, 1.0, "connect")
                tried.append({"ap": ap, "ok": True, "q": q, "down": down, "moved": moved})
                bad = quality.is_bad(q, goal, strict) or (goal == "fast" and down is not None and down < 5)
                if not bad:
                    return {"ok": True, "ap": ap, "q": q, "down": down, "moved": moved, "tried": tried,
                            "text": self.connect_text(ap, q, down, moved, goal)}
                cur = self.net.current()
            good = [t for t in tried if t.get("ok")]
            if good:     # 다 나빴으면 그중 나은 쪽에 남음
                best = max(good, key=lambda t: quality.reward(t["q"], goal, t.get("down")))
                if self.net.current().get("bssid") != best["ap"]["bssid"]:
                    self._connect(best["ap"], room_id, task_id, "시험한 것 중 가장 나음")
                return {"ok": True, "ap": best["ap"], "q": best["q"], "down": best.get("down"), "moved": True,
                        "tried": tried, "weak": True,
                        "text": "후보가 모두 좋지 않아 그중 나은 공유기에 연결했어요. " + quality.text(best["q"])}
            return {"ok": False, "tried": tried, "text": "공유기에 연결하지 못했어요"}

    def connect_bssid(self, bssid: str, room_id, task_id=None) -> dict:
        with self.lock:
            scan = self.net.scan()
            ap = next((a for a in scan["aps"] if a["bssid"] == bssid.lower()), None)
            if not ap:
                return {"ok": False, "text": "그 공유기가 지금 안 보여요"}
            r = self._connect(ap, room_id, task_id, "부탁받은 공유기", fresh=True)
            if r["ok"]:
                self.pinned_by = task_id or "button"
            return {"ok": r["ok"], "ap": ap, "text": "연결했어요" if r["ok"] else "연결하지 못했어요"}

    def pin(self, task_id: str | None, room_id=None) -> dict:
        cur = self.net.current()
        if not cur.get("connected"):
            return {"ok": False, "text": "와이파이에 연결돼 있지 않아요"}
        r = self.net.connect(cur["bssid"], cur.get("profile") or cur.get("ssid"))
        if r["ok"]:
            self.pinned_by = task_id
            self.db.add_event(self.clock.now(), "pin", room_id, cur["bssid"], {}, task_id)
        return {"ok": r["ok"], "ap": cur, "text": "지금 공유기에 고정했어요" if r["ok"] else "고정하지 못했어요"}

    def release(self, task_id: str | None = None, room_id=None, force: bool = False) -> dict:
        if not force and self.pinned_by and task_id and self.pinned_by != task_id:
            return {"ok": True, "skipped": True, "text": "다른 작업이 고정한 것이라 그대로 둬요"}
        cur = self.net.current()
        r = self.net.release(cur.get("profile") or cur.get("ssid") or "")
        self.pinned_by = None
        self.db.add_event(self.clock.now(), "release", room_id, r.get("bssid"), {"ok": r["ok"]}, task_id)
        return {"ok": r["ok"], "text": "고정을 풀었어요. 이제 Windows가 공유기를 고릅니다" if r["ok"] else "고정을 풀지 못했어요"}

    def connect_text(self, ap: dict, q: dict, down, moved: bool, goal: str) -> str:
        name = self.ap_name(ap.get("bssid"), ap.get("band"), ap.get("label"))
        head = f"{name}에 연결했어요" if moved else f"지금 공유기({name})가 가장 알맞아 그대로 둬요"
        tail = quality.text(q)
        if down is not None:
            tail += f", 속도 {down:.0f}Mbps"
        return f"{head}. {tail}"
