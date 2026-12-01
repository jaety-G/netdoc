"""학교 가상 캠퍼스 (11/27): 직접 모은 아리관301·306·607호 기록으로 움직이는 와이파이. assist/net.py SimNet과 같은 함수를 준다.

- 공유기·신호·대역: assist/campus_model.json (assist/campus_build.py가 실제 기록에서 만듦)
- 잴 때마다(probe) 그 공유기·그 시간대에 실제로 잰 5초 기록 하나를 뽑아 돌려줌. 그래서 latency·jitter·packet loss·속도,
  갑자기 3Mbps로 무너지는 순간, Windows가 다른 공유기로 옮겨 버림(옮겨짐), 연결 끊김(실패), 인터넷 안 됨이 실제 비율대로 나옴
- 그 시간대 기록이 없으면 다른 시간대, 그 공유기 기록이 없으면 같은 강의실의 신호가 비슷한 공유기 기록을 빌림
- 일부러 일으키는 사고: 와이파이 끄기(set_radio), 공유기 망가뜨리기(degrade), 강의실 이동(move), 공유기 목록 읽기 실패(faults)
SimNet(옛 가상 캠퍼스, 손으로 정한 공유기 6개)은 기존 시험이 쓰므로 그대로 둔다. --sim 화면과 실사용 시험은 이것을 쓴다.
"""
from __future__ import annotations

import json
import random
import threading
from pathlib import Path

from . import quality
from .net import normalize

MODEL = Path(__file__).with_name("campus_model.json")
SSID = "ANYANG_UNIV"
PROFILES = [SSID]
HOTSPOT = {"bssid": "d6:8d:26:11:22:33", "ssid": "민수의 iPhone", "band": "2.4GHz", "channel": 11, "quality": 64}
SCAN_FAIL = 0.01            # 공유기 목록 읽기가 가끔 실패 (11/25 팀원 PC에서 실제로 있었음, faults=True일 때)
NO_NET_SEC = 20             # '인터넷 안 됨' 틱이 뽑히면 이만큼 인터넷이 안 됨


def _freq(band: str, ch: int) -> int:
    if band == "2.4GHz":
        return (2407 + 5 * ch) * 1000
    if band == "6GHz":
        return (5950 + 5 * ch) * 1000
    return (5000 + 5 * ch) * 1000


class CampusNet:
    sim = True

    def __init__(self, clock=None, here: str | None = "아리관306호", seed: int | None = None, model: dict | None = None,
                 faults: bool = True):
        from .clock import RealClock
        self.clock = clock or RealClock()
        self.lock = threading.RLock()
        self.rng = random.Random(seed)
        m = model or json.loads(MODEL.read_text(encoding="utf-8"))
        self.rooms = {room: {a["bssid"]: a for a in v["aps"]} for room, v in m["rooms"].items()}
        self.here = here if here in self.rooms or here is None else next(iter(self.rooms))
        self.faults = faults
        self.cur: str | None = None
        self.pinned = False
        self.radio_state = "On"
        self.apps: set[str] = set()
        self.download_mbps = 0.0
        self.rx_bytes = 0
        self._last_t = self.clock.now()
        self.forced: dict[str, float] = {}
        self.no_net_until = None
        self.portal = False                   # True면 학교 로그인이 풀린 상태 (set_portal)
        self.calls: list[tuple] = []
        self.events: list[dict] = []          # 가상 캠퍼스에서 일어난 사고 (시험 보고서용)
        self._windows_pick()

    # ------------------------------------------------------------ 내부
    def _room(self) -> dict:
        return self.rooms.get(self.here or "", {})

    def _visible(self) -> list[dict]:
        if self.radio_state != "On":
            return []
        return [a for a in self._room().values() if a["quality"] >= 15]

    def _period(self) -> str:
        h = self.clock.now().hour
        return "오전" if h < 12 else ("오후" if h < 18 else "저녁")

    def _ticks(self, b: str) -> list:
        """이 공유기·지금 시간대의 실제 기록 (없으면 다른 시간대, 그것도 없으면 신호가 비슷한 공유기 기록)"""
        room = self._room()
        a = room.get(b)
        if not a:
            return []
        t = a["ticks"].get(self._period()) or [x for v in a["ticks"].values() for x in v]
        if t:
            return t
        near = sorted((x for x in room.values() if x["ticks"]), key=lambda x: abs(x["quality"] - a["quality"]))
        return [y for v in near[0]["ticks"].values() for y in v] if near else []

    def _draw(self, b: str) -> list:
        t = self._ticks(b)
        return self.rng.choice(t) if t else ["성공", 5.0, 3.0, 0.0, 30.0]

    def _windows_pick(self) -> None:
        """Windows: 지금 공유기가 안 보이면 저장된 와이파이 중 신호가 가장 센 곳으로 (고정돼 있으면 그냥 끊김)"""
        vis = {a["bssid"]: a for a in self._visible()}
        if self.cur and self.cur in vis:
            return
        if self.pinned:
            self.cur = None
            return
        self.cur = max(vis.values(), key=lambda a: a["quality"])["bssid"] if vis else None

    def _tick(self) -> None:
        now = self.clock.now()
        dt = max(0.0, (now - self._last_t).total_seconds())
        self.rx_bytes += int(self.download_mbps * 125000 * dt)
        self._last_t = now

    def _event(self, kind: str, **kw) -> None:
        self.events.append({"t": self.clock.now().isoformat(timespec="seconds"), "kind": kind, **kw})

    def _ap(self, a: dict) -> dict:
        return {"ssid": a["ssid"], "bssid": a["bssid"], "quality": a["quality"], "freq_khz": _freq(a["band"], a["channel"]),
                "channel": a["channel"]}

    # ------------------------------------------------------------ 개발 도구용
    def move(self, place: str | None) -> None:
        with self.lock:
            self._tick()
            self.here = place if place in self.rooms else None
            self._windows_pick()

    def set_app(self, name: str, on: bool) -> None:
        (self.apps.add if on else self.apps.discard)(name)

    def set_download(self, mbps: float) -> None:
        self._tick()
        self.download_mbps = max(0.0, float(mbps))

    def degrade(self, bssid: str, loss: float | None) -> None:
        if loss is None:
            self.forced.pop(bssid, None)
        else:
            self.forced[bssid] = loss

    def set_radio(self, state: str) -> None:
        with self.lock:
            self.radio_state = state
            self._windows_pick()

    def set_portal(self, on: bool) -> None:
        self.portal = bool(on)

    # ------------------------------------------------------------ 공통 함수 (LiveNet·SimNet과 같음)
    def raw(self) -> dict:
        with self.lock:
            self._windows_pick()
            cur = {}
            if self.cur:
                a = self._room()[self.cur]
                cur = {"ssid": a["ssid"], "bssid": self.cur, "profile": a["ssid"], "quality": a["quality"], "state": 1}
            bss = [self._ap(a) for a in self._visible() if a["bssid"] == self.cur or self.rng.random() < max(0.3, a["visible"])]
            if self.here == "아리관306호" and self.radio_state == "On":
                bss.append(self._ap(HOTSPOT))
            return {"ok": True, "scanned": True, "bss": bss, "current": cur, "profiles": list(PROFILES)}

    def scan(self, fresh: bool = True) -> dict:
        self.calls.append(("scan",))
        if self.faults and self.rng.random() < SCAN_FAIL:      # LiveNet.scan과 같은 모양으로 (예외 대신 빈 목록 + error)
            self._event("scan_fail")
            return {"aps": [], "current": {"connected": False}, "hidden": 0, "error": "bssids: 출력 없음 (가상 캠퍼스 일부러)"}
        return normalize(self.raw())

    def current(self) -> dict:
        return self.scan(fresh=False)["current"]

    def probe(self, count: int = 10) -> dict:
        with self.lock:
            self._tick()
            self._windows_pick()
            self.calls.append(("probe", self.cur))
            if not self.cur:
                return quality.summarize_ping({"target": "", "sent": 0})
            res, rtt, jit, loss, _ = self._draw(self.cur)
            if res == "옮겨짐":              # Windows가 다른 공유기로 옮겨 버림 (고정돼 있어도 실제로 있었음)
                others = [a for a in self._visible() if a["bssid"] != self.cur]
                if others:
                    new = max(others, key=lambda a: a["quality"] * self.rng.uniform(0.7, 1.0))["bssid"]
                    self._event("roam", frm=self.cur, to=new)
                    self.cur = new
                    res, rtt, jit, loss, _ = self._draw(self.cur)
            if res == "실패":                # 연결이 끊김 (고정이 아니면 Windows가 곧 다시 붙음)
                self._event("drop", bssid=self.cur)
                self.cur = None
                return quality.summarize_ping({"target": "", "sent": 0})
            if res == "인터넷 안 됨":
                self.no_net_until = self.clock.now().timestamp() + NO_NET_SEC
                self._event("no_internet", bssid=self.cur)
            loss = min(1.0, (loss or 0.0) + self.forced.get(self.cur, 0.0))
            rtt, jit = rtt if rtt is not None else 4.0, jit if jit is not None else 2.0
            rtts = [max(1, int(rtt + self.rng.uniform(-jit, jit))) for _ in range(count) if self.rng.random() >= loss]
            return quality.summarize_ping({"target": "10.0.0.1", "sent": count, "rtts": rtts})

    def internet_ok(self) -> bool:
        if self.portal:             # 학교 와이파이 로그인 만료 흉내: 공유기는 되는데 인터넷만 안 됨
            return False
        return bool(self.cur) and not (self.no_net_until and self.clock.now().timestamp() < self.no_net_until)

    def speed(self, mb: int = 10, seconds: float = 6) -> float | None:
        with self.lock:
            self.calls.append(("speed", self.cur))
            if not self.internet_ok():
                return None
            sp = [x[4] for x in self._ticks(self.cur) if x[4] is not None]
            d = self.rng.choice(sp) if sp else 30.0
            if self.cur in self.forced:
                d *= max(0.05, 1 - self.forced[self.cur] * 2)
            return round(max(0.3, d - self.download_mbps * 0.8), 1)

    def connect(self, bssid: str, profile: str, fresh: bool = False) -> dict:
        with self.lock:
            self.calls.append(("connect", bssid))
            b = bssid.lower()
            a = self._room().get(b)
            if self.radio_state != "On" or not a or a["ssid"] != profile or a["quality"] < 15:
                self._windows_pick()
                return {"ok": False, "bssid": self.cur, "error": "그 공유기가 지금 안 보여요"}
            if self._draw(b)[0] == "실패":   # 실제 기록의 연결 실패 비율대로
                self._event("connect_fail", bssid=b)
                return {"ok": False, "bssid": self.cur, "error": "연결 시간 초과 (가상 캠퍼스)"}
            self.cur, self.pinned = b, True
            return {"ok": True, "bssid": b, "error": ""}

    def release(self, profile: str) -> dict:
        with self.lock:
            self.calls.append(("release",))
            self.pinned = False
            self._windows_pick()
            return {"ok": True, "bssid": self.cur, "error": ""}

    def radio(self) -> str | None:
        return self.radio_state

    def radio_on(self) -> dict:
        with self.lock:
            self.calls.append(("radio_on",))
            if self.radio_state == "Disabled":
                return {"ok": False, "error": "Wi-Fi is switched off in hardware (Fn key or switch)"}
            self.radio_state = "On"
            self.pinned = False
            self._windows_pick()
            return {"ok": True, "error": ""}

    def activity(self, names: list[str]) -> dict:
        with self.lock:
            self._tick()
            return {"running": [n for n in names if n in self.apps], "rx_bytes": self.rx_bytes}

    def state(self) -> dict:
        """개발 도구 표시용"""
        return {"here": self.here, "cur": self.cur, "pinned": self.pinned, "apps": sorted(self.apps),
                "radio": self.radio_state, "download_mbps": self.download_mbps, "places": list(self.rooms),
                "now": self.clock.now().isoformat(timespec="seconds"), "forced": self.forced,
                "campus": "학교 (실제 기록)", "events": self.events[-20:]}
