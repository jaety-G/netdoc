"""와이파이 읽기·연결. 실제 PC(LiveNet)는 도구 게이트웨이의 허용된 명령만 쓰고, 시뮬레이션(SimNet)은 가상 캠퍼스다.

둘 다 같은 함수를 준다:
  scan()        주변 공유기 (연결할 수 있는 것만: 이 PC에 저장된 와이파이 이름) + 지금 연결
  current()     지금 연결 (스캔 없이, 빠름)
  probe()       연결 품질 (공유기에 10번, 약 2초) → assist/quality.py summarize_ping 모양
  speed(mb)     다운로드 속도 (Mbps)
  connect(b, p) 그 공유기에 연결하고 고정 (P24 apply: 저장된 프로필 + 공유기 주소)
  release(p)    고정 풀기 (P24 release: Windows가 다시 고르게)
  radio()       와이파이 켜짐 여부 'On' / 'Off'(빠른 설정·비행기 모드) / 'Disabled'(기기 스위치) / None(모름)
  radio_on()    와이파이 켜기 (P14 apply, 학생이 승인한 계획에서만)
  activity(ns)  실행 중인 프로그램, 와이파이로 받은 바이트

개인정보: 저장된 와이파이가 아닌 공유기(주변 개인 핫스팟 등)는 scan() 결과에서 뺀다 → 기록에도 남지 않는다.
"""
from __future__ import annotations

import random
import threading
import time

from . import quality


def _band(freq_khz) -> str:
    from checks.c02_wifi import band_of
    return band_of(freq_khz) or ""


def normalize(raw: dict | None) -> dict:
    """bssid.ps1 결과 → {aps: [연결할 수 있는 공유기], current: {...}, hidden: 뺀 공유기 수}"""
    from modes import campus
    raw = raw or {}
    cur = dict(raw.get("current") or {})
    connected = bool(cur.get("bssid")) and int(cur.get("state", 1) or 0) == 1
    near = campus.nearby(raw, cur.get("bssid"), limit=0)
    saved = {str(p) for p in (raw.get("profiles") or [])}
    if cur.get("ssid"):
        saved.add(str(cur.get("profile") or cur["ssid"]))
    aps = []
    for a in near:
        ok = a["current"] or a.get("connectable") or a["ssid"] in saved
        if ok:
            aps.append({"bssid": a["bssid"], "ssid": a["ssid"], "quality": a["quality"], "band": a["band"],
                        "channel": a["channel"], "label": a.get("label") or a.get("name"), "current": a["current"],
                        "connectable": True, "profile": a["ssid"]})
    me = next((a for a in aps if a["current"]), None)
    current = {"connected": connected, "ssid": cur.get("ssid"), "bssid": str(cur.get("bssid") or "").lower() or None,
               "profile": cur.get("profile") or cur.get("ssid"), "quality": cur.get("quality"),
               "band": (me or {}).get("band")}
    return {"aps": aps, "current": current, "hidden": len(near) - len(aps)}


class LiveNet:
    """실제 노트북 (Windows). 설정을 바꾸는 명령(P24)은 학생이 부탁했거나 승인한 계획에서만 부른다."""
    sim = False
    CTX_TTL_SEC = 60.0

    def __init__(self, gateway=None):
        from gateway import Gateway
        self.gw = gateway or Gateway()
        self._ctx: dict | None = None
        self._ctx_at: float = 0.0
        self.lock = threading.RLock()        # 스캔하는 동안 연결을 바꾸지 않게 (한 번에 하나)

    def _trim(self) -> None:
        a = self.gw.audit
        if len(a) > 400:                    # 몇 시간씩 지켜보면 감사 기록이 계속 쌓임
            del a[:-200]

    def ctx(self, refresh: bool = False) -> dict:
        with self.lock:
            now = time.monotonic()
            stale = (
                refresh
                or self._ctx is None
                or (self._ctx_at > 0 and (now - self._ctx_at) >= self.CTX_TTL_SEC)
            )
            if stale:
                try:
                    data = self.gw.run("context").data or {}
                    if data:
                        self._ctx = data
                        self._ctx_at = now
                except Exception:
                    pass
            return self._ctx if self._ctx is not None else {}

    def _guid(self) -> dict:
        g = (self.ctx().get("adapter") or {}).get("guid")
        return {"Guid": g} if g else {}

    def scan(self, fresh: bool = True) -> dict:
        with self.lock:
            self._trim()
            try:
                raw = self.gw.run("bssids", Scan=1 if fresh else 0, Ies=1 if fresh else 0).data or {}
            except Exception as e:
                return {"aps": [], "current": {"connected": False}, "hidden": 0, "error": str(e)}
            return normalize(raw)

    def current(self) -> dict:
        return self.scan(fresh=False)["current"]

    def probe(self, count: int = 10) -> dict:
        with self.lock:
            try:
                d = self.gw.run("ping_gw", AutoGateway=1, Count=count, IntervalMs=200, TimeoutMs=1000,
                                EarlyStopAfter=5).data
            except Exception as e:
                return quality.summarize_ping({"error": str(e)})
            return quality.summarize_ping(d)

    def speed(self, mb: int = 10, seconds: float = 6) -> float | None:
        return self.speed_detail(mb, seconds).get("down_mbps")

    def speed_detail(self, mb: int = 10, seconds: float = 6) -> dict:
        """checks/speed.py 결과 그대로 (down_mbps, bytes, errors…). 수집(assist/collect.py)도 이 측정을 써서 기준을 맞춤"""
        from checks.speed import measure
        c = self.ctx()
        with self.lock:
            try:
                return measure(self.gw, max_mb=mb, seconds=seconds, streams=4,
                               gateway_ip=((c.get("ip") or {}).get("gateways") or [None])[0],
                               index=(c.get("adapter") or {}).get("index"))
            except Exception as e:
                return {"down_mbps": None, "bytes": 0, "errors": [f"{type(e).__name__}: {e}"]}

    def _p24(self, **args) -> dict:
        with self.lock:
            try:
                r = self.gw.run("rx_P24", requester="user", approved=True, chosen_by="assistant", **args,
                                **self._guid())
            except Exception as e:
                return {"ok": False, "error": str(e)}
            return r.data or {"ok": False, "error": "출력 없음"}

    def connect(self, bssid: str, profile: str, fresh: bool = False) -> dict:
        """fresh: 방금 새로 스캔했으면 P24가 다시 스캔하지 않음 (약 4초)"""
        r = self._p24(Action="apply", Bssid=bssid, WifiProfile=profile, **({"Fresh": 1} if fresh else {}))
        now = str(((r.get("data") or {}).get("bssid")) or "").lower()
        return {"ok": bool(r.get("ok")) and (not now or now == bssid.lower()), "bssid": now or None,
                "error": r.get("error") or ""}

    def release(self, profile: str) -> dict:
        r = self._p24(Action="release", WifiProfile=profile)
        return {"ok": bool(r.get("ok")), "bssid": str(((r.get("data") or {}).get("bssid")) or "").lower() or None,
                "error": r.get("error") or ""}

    def radio(self) -> str | None:
        try:
            return (self.gw.run("radio").data or {}).get("state") or None
        except Exception:
            return None

    def internet_ok(self) -> bool:
        """인터넷이 실제로 되나: Cloudflare에서 1KB (assist/collect.py와 같은 확인). 학교 로그인이 풀리면 HTTPS가 막혀 안 됨"""
        from .collect import internet_ok
        return internet_ok()

    def radio_on(self) -> dict:
        with self.lock:
            try:
                r = self.gw.run("rx_P14", requester="user", approved=True, chosen_by="assistant", Action="apply")
            except Exception as e:
                return {"ok": False, "error": str(e)}
            d = r.data or {}
            return {"ok": bool(d.get("ok")), "error": d.get("error") or ""}

    def activity(self, names: list[str]) -> dict:
        from gateway.readonly import PROCS
        names = [n for n in names if n in PROCS][:8]
        try:
            d = self.gw.run("activity", **({"Names": names} if names else {})).data or {}
        except Exception as e:
            return {"running": [], "rx_bytes": None, "error": str(e)}
        return {"running": list(d.get("running") or []), "rx_bytes": d.get("rx_bytes")}


# ---------------------------------------------------------------- 시뮬레이션 캠퍼스
# 실측에서 본 것을 그대로 담음: 신호가 센 공유기가 느리거나 붐비고(아리관 306호 신호 83%에 0.4Mbps, 11/12),
# 같은 공유기의 5GHz 쪽이 훨씬 빠르고(1.0 → 30.3Mbps, 11/9), 시간대에 따라 같은 공유기가 크게 달라짐.
SIM_ROOMS = ("아리관306호", "아리관305호", "도서관3층", "복도")
SIM_APS = [
    # bssid, ssid, freq, {장소: 신호}, 지연, 흔들림, 손실, 속도, 붐비는 시간(시작, 끝)
    ("70:5d:cc:30:06:01", "ANYANG_UNIV", 2437000, {"아리관306호": 92, "아리관305호": 66, "복도": 60}, 6, 4, 0.0, 12, (10, 13)),
    ("70:5d:cc:30:06:02", "ANYANG_UNIV", 5180000, {"아리관306호": 74, "아리관305호": 38}, 4, 2, 0.0, 140, None),
    ("70:5d:cc:30:05:01", "ANYANG_UNIV", 5745000, {"아리관305호": 86, "아리관306호": 57, "복도": 52}, 6, 5, 0.02, 60, None),
    ("70:5d:cc:30:05:02", "ANYANG_UNIV", 2412000, {"아리관305호": 81, "아리관306호": 44}, 9, 12, 0.05, 15, None),
    ("44:1e:98:4c:03:01", "ANYANG_UNIV", 5220000, {"도서관3층": 82}, 4, 3, 0.0, 210, (14, 17)),
    ("44:1e:98:4c:03:02", "ANYANG_UNIV", 5500000, {"도서관3층": 67}, 5, 3, 0.0, 95, None),
    # 저장되지 않은 와이파이: 화면·기록에 나오면 안 됨
    ("d6:8d:26:11:22:33", "민수의 iPhone", 2462000, {"아리관306호": 70}, 0, 0, 0, 0, None),
    ("88:36:6c:01:02:03", "KT_GiGA_5G", 5180000, {"도서관3층": 40, "아리관305호": 30}, 0, 0, 0, 0, None),
]
SIM_PROFILES = ["ANYANG_UNIV"]


class SimNet:
    """가상 캠퍼스. 학생이 있는 곳(here)을 개발 도구에서 바꿔 '강의실로 걸어가기'를 흉내 낸다."""
    sim = True

    def __init__(self, clock=None, here: str | None = "복도", seed: int = 7):
        from .clock import RealClock
        self.clock = clock or RealClock()
        self.lock = threading.RLock()
        self.here = here
        self.rng = random.Random(seed)
        self.aps = {a[0]: {"bssid": a[0], "ssid": a[1], "freq_khz": a[2], "q": a[3], "rtt": a[4], "jit": a[5],
                           "loss": a[6], "down": a[7], "busy": a[8]} for a in SIM_APS}
        self.cur: str | None = None
        self.pinned = False
        self.apps: set[str] = set()
        self.download_mbps = 0.0
        self.rx_bytes = 0
        self._last_t = self.clock.now()
        self.forced: dict[str, float] = {}      # 시연: 이 공유기를 일부러 나쁘게 (손실 비율)
        self.radio_state = "On"                 # 'Off'면 와이파이 꺼짐 (아무 공유기도 안 보이고 연결 끊김)
        self.calls: list[tuple] = []
        self._windows_pick()

    # 개발 도구용
    def move(self, place: str | None) -> None:
        with self.lock:
            self._tick()
            self.here = place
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

    # 내부
    def _tick(self) -> None:
        now = self.clock.now()
        dt = max(0.0, (now - self._last_t).total_seconds())
        self.rx_bytes += int(self.download_mbps * 125000 * dt)
        self._last_t = now

    def _quality(self, b: str) -> int:
        return int(self.aps[b]["q"].get(self.here or "", 0))

    def _visible(self) -> list[str]:
        if self.radio_state != "On":
            return []
        return [b for b in self.aps if self._quality(b) > 0]

    def _windows_pick(self) -> None:
        """Windows: 지금 공유기가 안 보이면 저장된 와이파이 중 신호가 가장 센 곳으로 (고정돼 있으면 그냥 끊김)"""
        vis = [b for b in self._visible() if self.aps[b]["ssid"] in SIM_PROFILES and self._quality(b) >= 20]
        if self.cur and self.cur in vis:
            return
        if self.pinned:
            self.cur = None
            return
        self.cur = max(vis, key=self._quality) if vis else None

    def _busy(self, b: str) -> bool:
        bz = self.aps[b]["busy"]
        h = self.clock.now().hour
        return bool(bz and bz[0] <= h < bz[1])

    def _ap(self, b: str) -> dict:
        a = self.aps[b]
        from checks.c02_wifi import channel_of
        return {"ssid": a["ssid"], "bssid": b, "quality": self._quality(b), "freq_khz": a["freq_khz"],
                "channel": channel_of(a["freq_khz"])}

    def raw(self) -> dict:
        with self.lock:
            self._windows_pick()
            cur = {}
            if self.cur:
                cur = {"ssid": self.aps[self.cur]["ssid"], "bssid": self.cur, "profile": self.aps[self.cur]["ssid"],
                       "quality": self._quality(self.cur), "state": 1}
            return {"ok": True, "scanned": True, "bss": [self._ap(b) for b in self._visible()], "current": cur,
                    "profiles": list(SIM_PROFILES)}

    # 공통 함수
    def scan(self, fresh: bool = True) -> dict:
        self.calls.append(("scan",))
        return normalize(self.raw())

    def current(self) -> dict:
        return normalize(self.raw())["current"]

    def probe(self, count: int = 10) -> dict:
        with self.lock:
            self._tick()
            self._windows_pick()
            self.calls.append(("probe", self.cur))
            if not self.cur:
                return quality.summarize_ping({"target": "", "sent": 0})
            a = self.aps[self.cur]
            busy = self._busy(self.cur)
            loss = self.forced.get(self.cur, 0.25 if busy else a["loss"])
            if self.download_mbps > a["down"] * 0.7:          # 내 다운로드가 회선을 거의 다 쓰면 지연이 늘어남
                loss, extra = max(loss, 0.02), 40
            else:
                extra = 0
            q = self._quality(self.cur)
            base = a["rtt"] * (12 if busy else 1) + max(0, 60 - q) / 3 + extra
            jit = a["jit"] * (10 if busy else 1)
            rtts = []
            for _ in range(10):
                if self.rng.random() < loss:
                    continue
                rtts.append(max(1, int(base + self.rng.uniform(-jit, jit))))
            return quality.summarize_ping({"target": "10.0.0.1", "sent": 10, "rtts": rtts})

    def speed(self, mb: int = 10, seconds: float = 6) -> float | None:
        with self.lock:
            self.calls.append(("speed", self.cur))
            if not self.cur:
                return None
            a = self.aps[self.cur]
            d = a["down"] * (0.12 if self._busy(self.cur) else 1.0) * self.rng.uniform(0.85, 1.1)
            if self.cur in self.forced:
                d *= max(0.05, 1 - self.forced[self.cur] * 2)
            return round(max(0.3, d - self.download_mbps * 0.8), 1)

    def connect(self, bssid: str, profile: str, fresh: bool = False) -> dict:
        with self.lock:
            self.calls.append(("connect", bssid))
            b = bssid.lower()
            if self.radio_state != "On" or b not in self.aps or self._quality(b) < 15 or self.aps[b]["ssid"] != profile:
                self._windows_pick()
                return {"ok": False, "bssid": self.cur, "error": "그 공유기가 지금 안 보여요"}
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

    def internet_ok(self) -> bool:
        return bool(self.cur) and not getattr(self, "portal", False)    # portal: 학교 로그인 만료 흉내 (시험)

    def set_radio(self, state: str) -> None:
        """개발 도구·시험: 'On' / 'Off' / 'Disabled'"""
        with self.lock:
            self.radio_state = state
            self._windows_pick()

    def radio_on(self) -> dict:
        with self.lock:
            self.calls.append(("radio_on",))
            if self.radio_state == "Disabled":
                return {"ok": False, "error": "Wi-Fi is switched off in hardware (Fn key or switch)"}
            self.radio_state = "On"
            self.pinned = False
            self._windows_pick()          # 켜지면 Windows가 저장된 와이파이에 다시 붙음
            return {"ok": True, "error": ""}

    def activity(self, names: list[str]) -> dict:
        with self.lock:
            self._tick()
            return {"running": [n for n in names if n in self.apps], "rx_bytes": self.rx_bytes}

    def state(self) -> dict:
        """개발 도구 표시용"""
        return {"here": self.here, "cur": self.cur, "pinned": self.pinned, "apps": sorted(self.apps), "radio": self.radio_state,
                "download_mbps": self.download_mbps, "places": list(SIM_ROOMS),
                "now": self.clock.now().isoformat(timespec="seconds"), "forced": self.forced}


