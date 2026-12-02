"""공유기 고르기·연결·측정·학습을 한곳에서 (강의실 버튼과 작업 실행기가 같이 씀).

connect_best: 밴딧 1순위에 바로 연결 → 2초 재 보고 → 학습 → 나쁘면 다음 후보 (최대 max_tries).
              다른 공유기를 하나씩 다 재 보지 않는다 (예전 방식은 좋은 연결까지 83초, 11/12).
"""
from __future__ import annotations

import random
import time
import threading
from datetime import timedelta

from . import bandit, quality

SETTLE_SEC = 3.0            # 연결을 바꾼 뒤 IP를 다시 받고 안정될 때까지
ROOM_TTL_H = 3              # 강의실 버튼을 누른 지 이만큼 지나면 '지금 강의실'을 잊음
WIFI_ON_WAIT_SEC = 5.0      # 와이파이를 켠 뒤 주변 공유기를 다시 찾을 때까지
RETRY_AFTER_CONNECT_SEC = 4.0   # 연결 직후 응답이 없으면 이만큼 더 기다려 다시 잼 (IP를 늦게 받는 경우)
RECHECK_SEC = 2.0          # 연결 직후 '나쁨'이면 이만큼 뒤 한 번 더 재서 둘 다 나쁠 때만 다음 후보로 (11/30 실사용: 59ms 한 번 튐)
STRICT_NEW_QUALITY = 60    # '절대 안 끊기게': 이 강의실 기록이 있는 공유기만, 하나도 없으면 신호가 이만큼 센 것만 시험
FASTER_GAIN = 1.3           # '느려' 1단계: 기록상 이만큼(30%) 이상 빠른 공유기가 있을 때만 옮김


def fail_text(errors: list) -> str:
    """연결 실패 이유를 쉬운 말로 (11/27). 저장된 학교 와이파이 프로필이 없으면 P24가 연결할 수 없음 (WlanConnect 1168 = 찾지 못함)"""
    e = " ".join(str(x or "") for x in errors).lower()
    if "(1168)" in e or "profile" in e and ("not found" in e or "없" in e):
        return ("이 노트북에 학교 와이파이가 저장돼 있지 않아서 넷닥이 공유기를 고를 수 없어요. "
                "Windows 와이파이 목록에서 학교 와이파이에 한 번 직접 연결(로그인)해 주세요. 그다음부터는 넷닥이 골라 드려요")
    return "공유기에 연결하지 못했어요"


class Brain:
    def __init__(self, net, db, clock, rng: random.Random | None = None):
        self.net, self.db, self.clock = net, db, clock
        self.rng = rng or random.Random()
        self.room_id: int | None = None
        self.room_at = None
        self._mismatch: dict = {}           # room_mismatch 결과 (강의실 → (잰 때, 안 맞음))
        self.pinned_by: str | None = None       # 공유기를 고정한 작업 (None = 고정 안 함 / 강의실 버튼)
        self.guard_owner: str | None = None     # 지금 연결을 지키는 작업
        self.lock = threading.RLock()
        self._names: dict[tuple, int] = {}
        self._learned: dict[int, tuple] = {}

    def ap_name(self, bssid: str | None, band: str | None = None, label: str | None = None, short: bool = False) -> str:
        """사람이 부를 공유기 이름 (MAC 주소는 외우기 어려워서 화면·대화에 쓰지 않음).
        공유기가 알린 이름이 있으면 그것. 없으면 지금 장소 안의 번호 ('아리관306호 1번 공유기 (5GHz)', 11/30: 강의실마다 1번부터),
        장소를 모르면 넷닥 전체 번호 ('3번 공유기'). short=True면 장소 이름을 뺌 (AI가 '1번 공유기'라고만 써도 알아듣게)"""
        if label:
            return label
        b = str(bssid or "").lower()
        if not b:
            return "공유기"
        rid = self.here()
        room = self.db.room(rid) if rid else None
        key = (rid if room else None, b)
        if key not in self._names:          # 번호는 DB에 저장 (assist/db.py), 여기는 다시 묻지 않으려는 기억
            if room and b not in self._learned_in(rid):     # 이 강의실에서 아직 안 배운 공유기는 번호 대신 '새 공유기' (11/30)
                return "새 공유기" + (f" ({band})" if band else "")
            self._names[key] = self.db.ap_room_number(rid, b) if room else self.db.ap_number(b)
        head = f"{room['name']} " if room and not short else ""
        return f"{head}{self._names[key]}번 공유기" + (f" ({band})" if band else "")

    def _learned_in(self, room_id: int) -> set[str]:
        """이 강의실에서 배운 공유기 (30초 동안 다시 씀, 배우면 바로 비움)"""
        hit = self._learned.get(room_id)
        if not hit or time.monotonic() - hit[0] > 30:
            hit = (time.monotonic(), self.db.room_bssids(room_id))
            self._learned[room_id] = hit
        return hit[1]

    # 지금 강의실
    def set_room(self, room_id: int | None) -> None:
        self.room_id, self.room_at = room_id, self.clock.now()
        if room_id:
            self.db.touch_room(room_id, self.room_at)

    def here(self) -> int | None:
        if (self.room_id and self.room_at and not self.guard_owner
                and self.clock.now() - self.room_at > timedelta(hours=ROOM_TTL_H)):
            self.room_id = None
        return self.room_id

    # 순위
    def rank(self, room_id: int | None, goal: str = "stable", explore: bool = True, scan: dict | None = None):
        scan = scan or self.net.scan()
        obs = self.db.obs(room_id) if room_id else []
        # 와이파이 이름(SSID)은 바꾸지 않음: 지금 연결된 와이파이, 끊겨 있으면 이 강의실 기록에 가장 많은 와이파이 안에서만 고름
        # (11/30 실사용: 학교 와이파이에서 저장해 둔 다른 와이파이(0a:…)로 옮겨 연결 유지가 멈춤)
        cur = scan.get("current") or {}
        ssid = cur.get("ssid") if cur.get("connected") else None
        if not ssid and obs:
            names = [o.get("ssid") for o in obs if o.get("ssid")]
            ssid = max(set(names), key=names.count) if names else None
        aps = [a for a in scan["aps"] if not ssid or a.get("ssid") == ssid]
        return bandit.rank(obs, aps, goal, self.clock.now(), self.rng, explore), scan

    def room_mismatch(self, room_id: int | None) -> bool:
        """그 강의실 기록의 공유기가 지금 하나도 안 보이면 True (다른 곳에 있는데 강의실이 잘못 정해짐, 11/30 실사용).
        기록이 적거나(3개 미만) 지금 목록을 못 읽으면 판단하지 않음(False). 30초 동안 다시 씀"""
        if not room_id:
            return False
        now = time.monotonic()
        hit = self._mismatch.get(room_id)
        if hit and now - hit[0] < 30:
            return hit[1]
        known = {o["bssid"] for o in self.db.obs(room_id)}
        bad = False
        if len(known) >= 3:
            try:
                vis = {a["bssid"] for a in (self.net.scan(fresh=False).get("aps") or [])}
            except Exception:
                vis = set()
            bad = bool(vis) and not (known & vis)
        self._mismatch[room_id] = (now, bad)
        return bad

    def learn(self, room_id: int | None, ap: dict | None, q: dict, goal: str = "stable", down: float | None = None,
              weight: float = 1.0, source: str = "") -> float | None:
        if not room_id or not ap or not ap.get("bssid"):
            return None
        if self.room_mismatch(room_id):         # 강의실이 잘못 정해졌으면 그 강의실 기록에 넣지 않음 (기록이 뒤섞이지 않게)
            return None
        now = self.clock.now()
        g = goal if goal in quality.GOALS else "stable"
        r = quality.reward(q, g, down)
        self.db.add_obs(room_id, ap["bssid"], ap.get("ssid") or "", g, r, bandit.period_of(now), now, weight, source,
                        down if g == "fast" and q.get("connected") else None)
        if g in ("fast", "low_latency"):         # 속도·지연 기준 측정 시 안정 점수도 보조 기록
            self.db.add_obs(room_id, ap["bssid"], ap.get("ssid") or "", "stable", quality.reward(q, "stable"),
                            bandit.period_of(now), now, weight * 0.5, source)
        self._learned.pop(room_id, None)        # 새로 배웠으면 이름 번호를 바로 줄 수 있게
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

    def wifi_on(self, task_id: str | None = None) -> dict:
        """꺼진 와이파이 켜기 (P14, 학생이 승인한 계획에서만). 켜지면 Windows가 공유기를 다시 찾을 시간을 줌"""
        if not hasattr(self.net, "radio_on"):
            return {"ok": False, "text": "이 PC에서는 와이파이를 켤 수 없어요"}
        if self.net.radio() == "On":
            return {"ok": True, "text": "와이파이는 이미 켜져 있어요"}
        r = self.net.radio_on()
        self.db.add_event(self.clock.now(), "wifi_on" if r["ok"] else "wifi_on_fail", self.room_id, None,
                          {"error": r.get("error")}, task_id)
        if not r["ok"]:
            hw = "hardware" in (r.get("error") or "")
            return {"ok": False, "text": "와이파이가 노트북의 기기 스위치(Fn 키 등)로 꺼져 있어서 넷닥이 켤 수 없어요. 직접 켜 주세요"
                    if hw else f"와이파이를 켜지 못했어요 ({(r.get('error') or '')[:80]})"}
        self.clock.sleep(WIFI_ON_WAIT_SEC)
        return {"ok": True, "text": "와이파이를 켰어요"}

    def connect_best(self, room_id: int | None, goal: str = "stable", explore: bool = True,
                     task_id: str | None = None, max_tries: int = 2, cancel=None, strict: bool = False,
                     by_user: bool = False) -> dict:
        """밴딧 1순위에 연결하고 확인. 반환: {ok, ap, q, down, moved, tried, text}.
        by_user: 학생이 지금 바로 해 달라고 한 연결이면 지키는 작업이 있어도 연결 (11/27 실사용: 막혀서 '바꾸지 않았어요')"""
        with self.lock:
            if self.guard_owner and self.guard_owner != task_id and not by_user:
                return {"ok": False, "busy": True, "text": "다른 작업이 지금 연결을 유지하는 중이라 바꾸지 않았어요"}
            ranked, scan = self.rank(room_id, goal, explore=explore and not strict)
            if strict and room_id and ranked:    # 엄격한 부탁에서는 모르는 공유기를 시험하지 않음 (11/30 실사용: 기록 없는 신호 46% 공유기로 옮겨 끊김)
                known = self.db.room_bssids(room_id)
                ranked = ([a for a in ranked if str(a["bssid"]).lower() in known]
                          or [a for a in ranked if int(a.get("quality") or 0) >= STRICT_NEW_QUALITY] or ranked[:1])
            if not ranked:
                return {"ok": False, "text": "연결할 수 있는 학교 와이파이가 안 보여요", "tried": []}
            cur = scan["current"]
            tried = []
            # 원래 공유기도 비교 대상: 후보가 다 나쁘면 원래 공유기로 돌아감 (11/30 실사용: 좋던 공유기를 두고 시험한 나쁜 공유기로 가려다 끊김)
            orig = []
            if cur.get("connected") and cur.get("bssid") not in {a["bssid"] for a in ranked[:max(1, max_tries)]}:
                cur_ap = next((a for a in scan["aps"] if a["bssid"] == cur["bssid"]), None) or {
                    "bssid": cur["bssid"], "ssid": cur.get("ssid"), "profile": cur.get("profile") or cur.get("ssid"),
                    "band": cur.get("band"), "quality": cur.get("quality")}
                orig.append({"ap": cur_ap, "ok": True, "q": self.net.probe(), "moved": False, "original": True})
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
                q = self.probe_after_connect(moved, cancel)
                if q.get("connected") and quality.is_bad(q, goal, strict):     # 한 번 튄 값일 수 있어 한 번 더
                    if self.clock.sleep(RECHECK_SEC, cancel):
                        break
                    q2 = self.net.probe()
                    if q2.get("connected"):
                        q = q2
                down = self.net.speed(10) if goal == "fast" and q.get("connected") else None
                self.db.add_sample(self.clock.now(), room_id, ap, q, down, task_id)
                self.learn(room_id, ap, q, goal, down, 1.0, "connect")
                tried.append({"ap": ap, "ok": True, "q": q, "down": down, "moved": moved})
                bad = quality.is_bad(q, goal, strict) or (goal == "fast" and down is not None and down < 5)
                if not bad:
                    return {"ok": True, "ap": ap, "q": q, "down": down, "moved": moved, "tried": tried,
                            "text": self.connect_text(ap, q, down, moved, goal)}
                cur = self.net.current()
            if cancel is not None and cancel.is_set():
                return {"ok": False, "tried": tried, "text": "취소했어요"}
            good = [t for t in tried if t.get("ok")] + orig
            if good:     # 다 나빴으면 그중 나은 쪽에 남음 (원래 공유기 포함, 같은 점수면 원래 공유기)
                best = max(good, key=lambda t: (quality.reward(t["q"], goal, t.get("down")), bool(t.get("original"))))
                if self.net.current().get("bssid") != best["ap"]["bssid"]:
                    back = self._connect(best["ap"], room_id, task_id, "시험한 것 중 가장 나음")
                    if not back["ok"]:              # 한 번 더 (11/30 실사용: 실패했는데 '연결했어요'라고 말함)
                        back = self._connect(best["ap"], room_id, task_id, "시험한 것 중 가장 나음 (다시)")
                    if not back["ok"]:
                        self.pinned_by = None
                        return {"ok": False, "tried": tried,
                                "text": f"후보가 모두 좋지 않아 {self.ap_name(best['ap']['bssid'])}로 돌아가려 했는데 연결하지 못했어요. "
                                        "Windows가 다시 붙을 때까지 기다릴게요"}
                back_text = ("다른 후보가 더 낫지 않아 원래 공유기로 돌아왔어요. " if best.get("original")
                             else "후보가 모두 좋지 않아 그중 나은 공유기에 연결했어요. ")
                return {"ok": True, "ap": best["ap"], "q": best["q"], "down": best.get("down"), "moved": True,
                        "tried": tried, "weak": True, "text": back_text + quality.text(best["q"])}
            return {"ok": False, "tried": tried, "text": fail_text([t.get("error") for t in tried])}

    def faster(self, room_id: int | None, task_id: str | None = None, cancel=None) -> dict:
        """'느려' 1단계 (11/30): 배운 속도 기록으로 확실히 빠른 공유기가 있으면 재지 않고 바로 옮기고, 옮긴 뒤 3초만 재서 확인.
        기록이 없으면 신호 순으로 빠르게 고름(connect_best 속도 기준). 반환 {ok, improved, down, text}"""
        with self.lock:
            # 연결 유지 중이어도 함 (11/30): 학생이 느리다고 직접 말한 것. 고정은 연결 유지 작업 것으로 남겨 그 작업이 이어서 관리
            owner = self.guard_owner if self.guard_owner and self.guard_owner != task_id else None
            scan = self.net.scan()
            cur = scan["current"]
            ssid = cur.get("ssid") if cur.get("connected") else None
            # 속도 기록: 같은 시간대(오전·오후·저녁) 기록이 3개 이상인 공유기는 그것만 (시간대마다 속도가 크게 다름, 11/30)
            per = bandit.period_of(self.clock.now())
            speeds: dict[str, list[float]] = {}
            same: dict[str, list[float]] = {}
            for o in (self.db.obs(room_id) if room_id else []):
                if o.get("down_mbps") and (not ssid or o.get("ssid") == ssid):
                    speeds.setdefault(o["bssid"], []).append(float(o["down_mbps"]))
                    if o.get("period") == per:
                        same.setdefault(o["bssid"], []).append(float(o["down_mbps"]))
            avg = {b: sum(same[b]) / len(same[b]) if len(same.get(b, [])) >= 3 else sum(v) / len(v) for b, v in speeds.items()}
            visible = {a["bssid"]: a for a in scan["aps"] if int(a.get("quality") or 0) >= 45
                       and (not ssid or a.get("ssid") == ssid)}
            cur_b = cur.get("bssid") if cur.get("connected") else None
            cur_avg = avg.get(cur_b) if cur_b else None
            if cur_b and cur_avg is None and avg:       # 지금 공유기 기록이 없으면 먼저 3초 재서 그 값으로 비교 (11/30)
                cur_avg = self.net.speed(10, seconds=3)
            better = sorted((b for b in visible if b != cur_b and b in avg), key=lambda b: -avg[b])
            if not avg:                                  # 처음 가는 곳: 신호 순으로 2곳까지 재 보고 빠른 곳 (connect_best)
                r = self.connect_best(room_id, "fast", task_id=task_id, cancel=cancel, by_user=True)
                if owner and r.get("moved"):
                    self.pinned_by = owner              # 고정은 연결 유지 작업이 계속 가짐
                return {"ok": r.get("ok"), "improved": bool(r.get("moved")), "down": r.get("down"), "text": r["text"]}
            if not better or (cur_avg is not None and avg[better[0]] < cur_avg * FASTER_GAIN):
                down = self.net.speed(10, seconds=3) if cur_b else None
                name = self.ap_name(cur_b) if cur_b else "공유기"
                return {"ok": bool(cur_b), "improved": False, "down": down,
                        "text": f"기록상 지금 공유기({name})가 이 강의실에서 가장 빨라요"
                                + (f". 지금 {down:.0f}Mbps" if down else "")}
            ap = visible[better[0]]
            r = self._connect(ap, room_id, task_id, f"속도 기록 평균 {avg[better[0]]:.0f}Mbps", fresh=True)
            if not r["ok"]:
                return {"ok": False, "improved": False, "text": fail_text([r.get("error")])}
            self.pinned_by = owner or task_id or "button"
            if self.clock.sleep(SETTLE_SEC, cancel):
                return {"ok": False, "improved": False, "text": "멈췄어요"}
            q = self.probe_after_connect(True, cancel)
            down = self.net.speed(10, seconds=3) if q.get("connected") else None
            self.db.add_sample(self.clock.now(), room_id, ap, q, down, task_id)
            self.learn(room_id, ap, q, "fast", down, 1.0, "faster")
            name = self.ap_name(ap["bssid"], ap.get("band"))
            if cur_b and cur_avg and (down is None or down < cur_avg * 0.9):     # 기록만큼 안 나오면 원래 공유기로
                back = next((a for a in scan["aps"] if a["bssid"] == cur_b), None) or {
                    "bssid": cur_b, "ssid": cur.get("ssid"), "profile": cur.get("profile") or cur.get("ssid")}
                rb = self._connect(back, room_id, task_id, "옮겨 봤는데 더 느려서 되돌림")
                if not rb.get("ok"):
                    self.pinned_by = None
                    return {"ok": False, "improved": False, "down": down,
                            "text": f"{name}로 옮겨 봤는데 {down or 0:.0f}Mbps라 원래 공유기로 되돌리려 했지만 연결하지 못했어요"}
                return {"ok": True, "improved": False, "down": down,
                        "text": f"{name}로 옮겨 봤는데 {down or 0:.0f}Mbps라 원래 공유기로 되돌렸어요"}
            return {"ok": True, "improved": True, "down": down,
                    "text": f"더 빠른 {name}로 옮겼어요" + (f". 지금 {down:.0f}Mbps" if down else "")
                            + (f" (전 공유기 {cur_avg:.0f}Mbps)" if cur_avg else "")}

    def probe_after_connect(self, moved: bool = True, cancel=None) -> dict:
        """연결을 바꾼 직후 첫 측정이 전혀 응답이 없으면 IP를 늦게 받는 중일 수 있어 조금 더 기다려 한 번 더 (11/27).
        바로 '나쁨'으로 보고 또 옮기지 않게"""
        q = self.net.probe()
        if moved and (not q.get("connected") or q.get("loss", 0) >= 0.99):
            if not self.clock.sleep(RETRY_AFTER_CONNECT_SEC, cancel):
                q = self.net.probe()
        return q

    def connect_bssid(self, bssid: str, room_id, task_id=None) -> dict:
        with self.lock:
            scan = self.net.scan()
            ap = next((a for a in scan["aps"] if a["bssid"] == bssid.lower()), None)
            if not ap:
                return {"ok": False, "text": "그 공유기가 지금 안 보여요"}
            r = self._connect(ap, room_id, task_id, "부탁받은 공유기", fresh=True)
            if r["ok"]:
                self.pinned_by = task_id or "button"
            return {"ok": r["ok"], "ap": ap, "text": "연결했어요" if r["ok"] else fail_text([r.get("error")])}

    def pin(self, task_id: str | None, room_id=None) -> dict:
        with self.lock:
            cur = self.net.current()
            if not cur.get("connected"):
                return {"ok": False, "text": "와이파이에 연결돼 있지 않아요"}
            r = self.net.connect(cur["bssid"], cur.get("profile") or cur.get("ssid"))
            if r["ok"]:
                self.pinned_by = task_id
                self.db.add_event(self.clock.now(), "pin", room_id, cur["bssid"], {}, task_id)
            return {"ok": r["ok"], "ap": cur, "text": "지금 공유기에 고정했어요" if r["ok"] else "고정하지 못했어요"}

    def release(self, task_id: str | None = None, room_id=None, force: bool = False) -> dict:
        with self.lock:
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
