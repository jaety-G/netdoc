"""B 모드: 속도 개선 (연결은 되는데 느려요).

  1. 기본 검사 10개 (와이파이 신호·대역·공유기 후보·절전) + 속도 측정 2번 (흔들림 크기도 같이 잼)
  2. 병목 찾기: 와이파이 구간 / PC 안(백그라운드 전송) / 공유기 너머(회선·통신사)
  3. 시도 후보를 고르고 순서를 정함 (AI가 있으면 AI가, 없으면 규칙 순서)
  4. 하나씩: 백업 → 적용 → 잠깐 기다림 → 측정 → 흔들림보다 확실히 빨라졌으면 남김, 아니면 되돌림
  5. 보고: 처음 → 끝 속도, 남긴 것, 되돌린 것, PC로는 못 고치는 병목
데이터 요금 망(휴대폰 핫스팟 등)에서는 다운로드 없이 와이파이 연결 속도·공유기 지연으로만 판단한다.
"""
from __future__ import annotations

import re
import time
from typing import Callable

from checks.runner import run_all
from checks.speed import median_of
from prescriptions import engine

from . import grade
from prescriptions.catalog import CATALOG
import netdoc_cancel

MEASURE_MB = 25                 # 첫 측정에 받는 양 (MB)
MAX_MB = 60                     # 빠른 회선: 2.5초쯤 걸리는 양까지 늘리되 이 이상은 받지 않음 (실제 PC: 25MB가 0.8초)
MIN_GAIN = 0.12                 # 이만큼(12%) 이상 빨라져야 남긴다 (와이파이 속도는 원래 흔들림)
MIN_GAIN_MBPS = 2.0
SETTLE_SEC = {"P24": 4, "P25": 6, "P09": 15, "P10": 15, "P08": 2}   # 적용 뒤 연결이 자리 잡는 시간
TIME_LIMIT_SEC = 360
AP_TRIES = 2
NOISE_RETAKE = 0.3            # 처음 두 측정이 30% 넘게 다르면 한 번 더 잰다 (바꿀 것이 있을 때만)                    # 다른 공유기는 2곳까지 실제로 붙어 재 본다 (학교 실제 PC 11/9: 신호 81%인데 8.7Mbps, 옆 공유기 66Mbps)

WHY = {
    "P24": "같은 이름의 더 센 공유기가 있어요",
    "P25": "같은 공유기가 5GHz 와이파이를 다른 이름으로 내보내고 있어요",
    "P09": "혼잡한 2.4GHz를 쓰고 있어요",
    "P08": "와이파이 절전이 켜져 있어요",
    "P10": "무선 어댑터 절전(MIMO)이 켜져 있어요",
}
_MIMO_OFF = re.compile(r"no smps|안 함|disabled|off", re.I)


def candidates(findings: dict) -> list[str]:
    def m(c):
        return findings[c].metrics if c in findings else {}
    c2, c10 = m("C02"), m("C10")
    out = []
    if c2.get("connected") and c2.get("better_bss"):
        out.append("P24")
    if c2.get("connected") and c2.get("band_peer"):
        out.append("P25")
    if c2.get("band") == "2.4GHz":
        out.append("P09")
    if "C10" in findings and findings["C10"].status.value != "normal":
        out.append("P08")
    if c10.get("mimo") and not _MIMO_OFF.search(str(c10["mimo"])):
        out.append("P10")
    return out


def bottleneck(findings: dict, base: dict) -> list[dict]:
    """측정값으로 느린 곳을 짚는다. fixable=False는 PC에서 못 고치는 곳 (안내·신고서)."""
    def m(c):
        return findings[c].metrics if c in findings else {}
    c2 = m("C02")
    out = []
    sig, band = c2.get("signal"), c2.get("band")
    try:
        link = float(c2.get("rx_mbps") or 0) or None
    except ValueError:
        link = None
    down = base.get("down_mbps")
    if (sig is not None and sig < 70) or band == "2.4GHz" or c2.get("better_bss"):
        why = []
        if sig is not None and sig < 70:
            why.append(f"신호 {sig}%")
        if band == "2.4GHz":
            why.append("2.4GHz 대역")
        if c2.get("better_bss"):
            why.append(f"더 센 공유기(신호 {c2['better_bss']['quality']}%) 있음")
        if c2.get("band_peer"):
            why.append(f"같은 공유기의 5GHz 와이파이 '{c2['band_peer']['ssid']}' 있음")
        out.append({"where": "wifi", "fixable": True, "text": "와이파이 구간이 느려요: " + ", ".join(why)})
    cc = c2.get("channel_crowd") or {}
    if cc.get("level") == "busy":
        from checks.c02_wifi import crowd_text
        # 공유기 채널은 PC에서 못 바꿈. 같은 이름의 다른 공유기(다른 채널)로 옮기기는 아래 공유기 시도가 맡음
        out.append({"where": "channel", "fixable": False, "text": crowd_text(cc) + "."})
    bg = base.get("background") or {}
    # 회선 속도의 5%(최소 2Mbps) 이상일 때만: 실제 PC(11/7) 300Mbps 회선에서 1.1Mbps를 병목이라고 했음
    if (bg.get("rx_mbps") or 0) + (bg.get("tx_mbps") or 0) >= max(2.0, 0.05 * (down or 0)):
        out.append({"where": "pc", "fixable": False,
                    "text": f"측정 전부터 이 PC가 회선을 쓰고 있었어요 (받기 {bg.get('rx_mbps')}Mbps, 보내기 "
                            f"{bg.get('tx_mbps')}Mbps). Windows 업데이트나 클라우드 동기화가 돌고 있을 수 있어요."})
    if base.get("bloat_ms") is not None and base["bloat_ms"] >= 100:
        out.append({"where": "router", "fixable": False,
                    "text": f"다운로드 중에 지연이 {base['bloat_ms']:g}ms 늘어요. 공유기 대기열이 차는 현상이라 "
                            "PC에서는 못 고쳐요 (공유기의 QoS·SQM 설정으로 줄일 수 있어요)."})
    if down is not None and link and sig is not None and sig >= 70 and down < link * 0.25:
        out.append({"where": "line", "fixable": False,
                    "text": f"와이파이 연결은 {link:g}Mbps인데 실제 속도는 {down:g}Mbps예요. 와이파이보다 "
                            "회선(가입한 인터넷 속도)이나 공유기 너머가 한계일 가능성이 커요."})
    return out


def better(new: dict, best: dict, noise: float, metered: bool) -> tuple[bool, str]:
    """새 측정이 지금까지 가장 좋은 측정보다 '확실히' 나은가"""
    if not metered and new.get("down_mbps") is not None and best.get("down_mbps"):
        a, b = best["down_mbps"], new["down_mbps"]
        need = max(MIN_GAIN, noise * 1.5)
        lat_a, lat_b = (best.get("load_ext") or {}).get("median_ms"), (new.get("load_ext") or {}).get("median_ms")
        worse_lat = lat_a is not None and lat_b is not None and lat_b > lat_a * 1.5 + 10
        ok = b >= a * (1 + need) and b - a >= MIN_GAIN_MBPS and not worse_lat
        return ok, f"다운로드 {a:g} → {b:g}Mbps" + (", 지연 크게 늘어남" if worse_lat else "")
    # 다운로드 없이: 와이파이 연결 속도와 공유기 지연
    la, lb = best.get("link_mbps"), new.get("link_mbps")
    ga, gb = (best.get("idle_gw") or {}).get("median_ms"), (new.get("idle_gw") or {}).get("median_ms")
    link_up = la and lb and lb >= la * 1.15
    gw_down = ga is not None and gb is not None and gb <= ga * 0.75 and ga - gb >= 2
    gw_worse = ga is not None and gb is not None and gb > ga * 1.5 + 5
    return bool((link_up or gw_down) and not gw_worse), f"연결 속도 {la} → {lb}Mbps, 공유기 지연 {ga} → {gb}ms"


def next_size_mb(down_mbps: float | None, ms: int | None, cur: int) -> int:
    """다음 측정에 받을 양: 2초 안에 끝났으면 2.5초 분량으로 늘림 (TCP가 속도를 다 올리기 전에 끝나면 낮게 나옴)"""
    if not down_mbps or ms is None or ms >= 2000:
        return cur
    return max(cur, min(MAX_MB, int(down_mbps * 2.5 / 8) + 1))


class LiveSpeedBackend(engine.LiveBackend):
    size_mb = MEASURE_MB
    max_size_mb = MAX_MB
    used_mb = 0.0

    def measure(self, metered: bool) -> dict:
        from checks.speed import measure
        gw_ip = ((self.ctx.get("ip") or {}).get("gateways") or [None])[0]
        idx = (self.ctx.get("adapter") or {}).get("index")
        t = time.monotonic()
        r = measure(self.gw, max_mb=0 if metered else self.size_mb, gateway_ip=gw_ip, index=idx)
        r["wall_ms"] = int((time.monotonic() - t) * 1000)
        load = (r.pop("raw", None) or {}).get("load") or {}
        self.used_mb += (load.get("bytes") or 0) / 1048576
        self.size_mb = min(self.max_size_mb, next_size_mb(r.get("down_mbps"), load.get("ms"), self.size_mb))
        return r

    def wifi(self, only: tuple = ("C02", "C10")) -> dict:
        # 기준 정보는 처음 것을 다시 씀 (어댑터는 그대로, 실제 PC 11/9: 측정마다 기준 정보를 다시 모아 약 9초씩 더 걸림)
        return {f.id: f for f in run_all(only=list(only), save=False, gateway=self.gw, context=self.ctx).findings}

    def scan(self, ies: bool = False) -> dict:
        """주변 공유기 새로 스캔 (약 5초). 측정 중이 아닐 때만 부른다. ies=True면 공유기가 알리는 이름도 (modes/apinfo.py)"""
        return self.gw.run("bssids", Scan=1, Ies=1 if ies else 0).data or {}


class SimSpeedBackend(engine.SimBackend):
    """시뮬레이션: 기본 속도에 '효과 있는 처방'을 적용하면 몇 배 빨라진다 (화면·테스트용)."""

    def __init__(self, sim: str, base: float = 40.0, effects: dict | None = None, metered: bool = False,
                 delay: float = 0.0, noise: float = 0.0, ap: dict | None = None):
        super().__init__(sim, delay=delay)
        from checks.simulate import scenario
        self.bss = scenario(sim)[1]["C02"].get("bss") or {}
        self.home_ap = self.ap = ((self.bss.get("current") or {}).get("bssid") or "").lower()
        self.ap_override = ap or {}
        self.base, self.metered_net, self.noise = base, metered, noise
        self.effects = effects if effects is not None else {"P24": 2.6, "P25": 3.2, "P09": 1.9, "P08": 1.05, "P10": 1.0}
        self.on: set[str] = set()
        self.n = 0
        self.wait_scale = 0.0

    def call(self, rx, action, args, chosen_by):
        r = super().call(rx, action, args, chosen_by)
        if rx == "P24":                      # 공유기 옮기기: 처방이 아니라 '지금 붙은 공유기'가 바뀜
            if action == "backup":
                return {"ok": True, "data": {"bssid": self.ap, "profile": args.get("WifiProfile")}}
            if action == "release":          # 묶음 풀기: 시뮬레이션에서는 Windows가 지금 공유기를 그대로 고름
                self.released = True
                return {"ok": True, "data": {"bssid": self.ap}}
            self.ap = str(args.get("Bssid") or "").lower()
            return r
        if action == "apply":
            self.on.add(rx)
        elif action == "restore":
            self.on.discard(rx)
        return r

    def ap_mult(self, bssid: str) -> float:
        """시뮬레이션 속도 배율: 신호 비율 × 대역(2.4GHz → 5GHz면 3배)"""
        if bssid in self.ap_override:
            return self.ap_override[bssid]
        from checks.c02_wifi import band_of
        by = {str(b.get("bssid")).lower(): b for b in self.bss.get("bss") or []}
        cur, e = by.get(self.home_ap), by.get(bssid)
        if not cur or not e or bssid == self.home_ap:
            return 1.0
        f = int(e.get("quality") or 0) / max(1, int(cur.get("quality") or 1))
        b0, b1 = band_of(cur.get("freq_khz")), band_of(e.get("freq_khz"))
        if b0 != b1:
            f *= 3.0 if b1 in ("5GHz", "6GHz") else 1 / 3
        return round(f, 2)

    def scan(self, ies: bool = False) -> dict:
        cur = dict(self.bss.get("current") or {}, bssid=self.ap)
        return dict(self.bss, current=cur)

    fail_at: set = set()          # 이 번째 측정은 다운로드 실패로 (테스트용)
    size_mb = MEASURE_MB

    def measure(self, metered: bool) -> dict:
        self.n += 1
        if self.n in self.fail_at and not metered:
            return {"ok": True, "down_mbps": None, "errors": ["stream 0: (429) Too Many Requests"], "idle_gw": {},
                    "metered": self.metered_net, "load_ext": {}, "bloat_ms": None}
        mult = self.ap_mult(self.ap)
        for rx in self.on:
            mult *= self.effects.get(rx, 1.0)
        wobble = 1 + (self.noise if self.n % 2 else -self.noise)
        down = None if metered else round(self.base * mult * wobble, 1)
        gw = round(12 / mult, 1)
        return {"ok": True, "down_mbps": down, "idle_gw": {"median_ms": gw}, "idle_ext": {"median_ms": 30 + gw},
                "load_ext": {"median_ms": 60 + gw}, "load_gw": {"median_ms": gw * 2}, "bloat_ms": 30,
                "background": {"rx_mbps": 0.1, "tx_mbps": 0.0}, "metered": self.metered_net,
                "cost_type": "Fixed" if self.metered_net else "Unrestricted", "errors": [], "bytes": 0,
                "link_mbps": round(144 * mult)}

    def wifi(self, only: tuple = ("C02", "C10")) -> dict:
        sim = ("F10" if self.on & {r for r, e in self.effects.items() if e > 1.2} or self.ap_mult(self.ap) > 1.2
               else self.sim)
        return {f.id: f for f in run_all(sim=sim, only=list(only), save=False).findings}


def facts_text(base: dict, necks: list[dict], findings: dict) -> str:
    c2 = findings["C02"].metrics if "C02" in findings else {}
    parts = [f"다운로드 {base.get('down_mbps')}Mbps" if base.get("down_mbps") is not None else "다운로드 측정 안 함(데이터 요금 망)",
             f"와이파이 연결 {c2.get('rx_mbps')}Mbps, 신호 {c2.get('signal')}%, {c2.get('band')}",
             f"공유기 지연 {(base.get('idle_gw') or {}).get('median_ms')}ms",
             f"다운로드 중 지연 증가 {base.get('bloat_ms')}ms"]
    cc = c2.get("channel_crowd") or {}
    if cc:
        parts.append(f"지금 채널을 같이 쓰는 주변 공유기 {cc.get('strong')}대(신호 40% 이상)")
    return "[측정]\n" + ", ".join(parts) + "\n[병목]\n" + ("\n".join(n["text"] for n in necks) or "없음")


PlanFn = Callable[[dict, list[str]], dict | None]   # (측정·검사 요약, 후보) → {"order": [...], "reason": str}


def _link(findings: dict) -> float | None:
    try:
        return float(findings["C02"].metrics.get("rx_mbps") or 0) or None
    except (KeyError, ValueError):
        return None


def run_speed(findings: list, *, backend, emit: Callable[[str, dict], None], plan_fn: PlanFn | None = None,
              time_limit: float = TIME_LIMIT_SEC, store=None, run_id: str = "",
              skip_aps: set[str] | None = None) -> dict:
    """skip_aps: 이미 붙어 재 본 공유기 (A의 우회에서 시도한 것은 다시 시도하지 않음)"""
    t0 = time.monotonic()
    fs = {f.id: f for f in findings}

    measurements: list[dict] = []
    samples: list[dict] = []          # 속도 등급용: 어느 와이파이·공유기에서 몇 Mbps (modes/grade.py)
    c2 = fs.get("C02").metrics if fs.get("C02") else {}
    here = {"ssid": c2.get("ssid"), "bssid": c2.get("bssid")}
    names = grade.places(c2.get("ssid"), c2)
    where = dict(here)

    def take(label: str) -> dict:
        m = backend.measure(metered)
        if not metered and m.get("down_mbps") is None and getattr(backend, "size_mb", MEASURE_MB) > MEASURE_MB:
            # 실제 PC(11/7): 60MB로 늘린 두 번째 측정이 실패함 → 원인 기록을 남기고 25MB로 한 번 더
            emit("speed_retry", {"label": label, "errors": m.get("errors", [])[:3]})
            measurements.append({"label": label + " (실패)", "down_mbps": None, "errors": m.get("errors", [])[:3]})
            backend.size_mb = MEASURE_MB
            backend.max_size_mb = MEASURE_MB          # 이 망에서는 더 늘리지 않음
            m = backend.measure(metered)
        measurements.append({"label": label, "down_mbps": m.get("down_mbps"), "errors": m.get("errors", [])[:3]})
        if m.get("down_mbps"):
            samples.append(where | {"down_mbps": m["down_mbps"]})
        if m.get("link_mbps") is None:
            m["link_mbps"] = _link(backend.wifi(("C02",))) if hasattr(backend, "wifi") else None
        emit("speed_measure", {"label": label, **{k: m.get(k) for k in ("down_mbps", "idle_gw", "idle_ext",
                                                                         "load_ext", "bloat_ms", "link_mbps",
                                                                         "wall_ms", "script_ms", "idle_ms", "load_ms")},
                               "errors": m.get("errors", [])[:3]})
        return m

    probe = backend.measure(True)                       # 다운로드 없이: 데이터 요금 망인지, 대기 지연, 백그라운드
    metered = bool(probe.get("metered"))
    emit("speed_start", {"metered": metered, "cost_type": probe.get("cost_type"), "candidates": candidates(fs)})
    m1, m2 = take("처음 측정 1"), take("처음 측정 2")
    base = m2 | {"down_mbps": median_of([m1, m2], "down_mbps"), "background": probe.get("background")}
    noise = 0.1 if not metered else 0.0       # 측정이 하나뿐이면 흔들림을 모름 → 10%로 보고 조심스럽게
    if m1.get("down_mbps") and m2.get("down_mbps"):
        noise = abs(m1["down_mbps"] - m2["down_mbps"]) / max(m1["down_mbps"], m2["down_mbps"])
    if base.get("bloat_ms") is None and m1.get("bloat_ms") is not None:
        base["bloat_ms"], base["load_ext"] = m1["bloat_ms"], m1.get("load_ext")
    # 주변 공유기를 새로 스캔: 다른 공유기 후보와 채널 혼잡을 함께 본다 (기본 검사의 목록은 Windows가 기억해 둔 것이라
    # 1개~137개로 들쭉날쭉함, 실제 PC 11/7~11/11)
    scan = None
    if hasattr(backend, "scan"):
        try:
            scan = backend.scan()
        except Exception as e:  # 스캔 실패는 공유기 후보·채널 혼잡만 건너뜀
            emit("speed_scan_fail", {"error": str(e)})
    if scan and fs.get("C02"):
        from checks.c02_wifi import channel_crowd
        c2m = fs["C02"].metrics
        cc = channel_crowd(scan, c2m.get("bssid"), c2m.get("band"), c2m.get("channel"))
        if cc:
            c2m["channel_crowd"] = cc
    necks = bottleneck(fs, base)
    emit("speed_bottleneck", {"bottlenecks": necks, "noise_pct": round(noise * 100, 1),
                              "crowd": (fs["C02"].metrics.get("channel_crowd") if fs.get("C02") else None)})

    # 다른 공유기: 신호 점수로 하나를 고르던 P24·P25 대신, 후보 공유기에 실제로 붙어 재 본다 (modes/roam.py)
    ap_items = []
    if scan is not None:
        from . import roam
        skip = {b.lower() for b in (skip_aps or set())}
        aps = [c for c in roam.candidates(scan, AP_TRIES + len(skip))
               if str(c["bssid"]).lower() not in skip][:AP_TRIES]
        ap_items = [{"rx": "P24", "key": f"AP-{c['bssid']}", "ap": c, "name": f"다른 공유기로: {c['kind']}",
                     "why": roam.ap_text(c), "args": {"Bssid": c["bssid"], "WifiProfile": c["profile"]}} for c in aps]
    cands = candidates(fs)
    if ap_items:
        cands = [r for r in cands if r not in ("P24", "P25")]
    order, reason, source = list(cands), "효과가 클 가능성 순서 (규칙)", "rule"
    if plan_fn and len(cands) > 1:
        p = plan_fn({"base": base, "bottlenecks": necks, "findings": fs}, cands)
        if p and p.get("order"):
            picked = [r for r in p["order"] if r in cands]
            order = picked + [r for r in cands if r not in picked]
            reason, source = p.get("reason") or reason, "ai"
    items = ap_items + [{"rx": r, "key": r, "name": CATALOG[r].name, "why": WHY.get(r, "")} for r in order]
    if not items:
        # 와이파이가 느린 곳으로 나왔는데 시도할 것이 없음 (공유기 한 대, 이미 5GHz, 절전 꺼짐): PC 설정으로는 못 고침
        # (실제 PC 11/11: 신호 57~62% 5GHz, 같은 이름의 다른 공유기 없음 → '와이파이가 느려요'와 '이미 충분'이 함께 나왔음)
        for nk in necks:
            if nk["where"] == "wifi" and nk["fixable"]:
                nk["fixable"] = False
                sig = (fs["C02"].metrics.get("signal") if fs.get("C02") else None)
                nk["text"] += (". 바꿔 볼 공유기·설정이 없어 PC 설정으로는 더 못 올려요"
                               + (f". 신호가 {sig}%라 공유기에 더 가까이 가거나 사이의 벽을 줄이면 빨라질 수 있어요" if sig and sig < 70 else ""))
    elif not metered and noise > NOISE_RETAKE and m1.get("down_mbps") and m2.get("down_mbps"):
        # 처음 두 측정이 크게 다르면(실제 PC 11/11: 125 vs 48Mbps) 무엇을 바꿔도 '확실히 빨라짐'을 가릴 수 없음 → 한 번 더 재서
        # 가까운 두 값으로 기준과 흔들림을 다시 잡는다
        m3 = take("처음 측정 3")
        vals = sorted(v for v in (m1.get("down_mbps"), m2.get("down_mbps"), m3.get("down_mbps")) if v)
        if len(vals) == 3:
            lo, hi = min(((vals[0], vals[1]), (vals[1], vals[2])), key=lambda p: (p[1] - p[0]) / p[1])
            noise = (hi - lo) / hi
            base = base | {"down_mbps": vals[1]}
            emit("speed_bottleneck", {"bottlenecks": necks, "noise_pct": round(noise * 100, 1), "retaken": True})
    emit("speed_plan", {"order": order, "reason": reason, "source": source, "names": [i["name"] for i in items],
                        "aps": len(ap_items)})

    best = base
    trials = []
    release, moved_by_windows = None, False
    pinned_ap = False

    def _safe_restore(rx: str, ctx: dict, bk: dict) -> str:
        rargs = engine.restore_args(rx, ctx, bk)
        if rargs is None:
            return " (복원할 백업값 없음)"
        try:
            rr = backend.call(rx, "restore", rargs, source)
        except Exception as e:
            return f" (되돌리기 실패: {type(e).__name__}: {e})"
        return "" if rr.get("ok") else f" (되돌리기 실패: {rr.get('error')})"

    try:
        for it in items:
            rx, key, name = it["rx"], it["key"], it["name"]
            ts = time.monotonic()

            def rec(result, message, **more):
                trials.append({"rx": rx, "key": key, "name": name, "result": result, "message": message,
                               "sec": round(time.monotonic() - ts, 1), **more})
            if netdoc_cancel.requested():
                rec("skipped", "취소")
                continue
            if time.monotonic() - t0 > time_limit:
                rec("skipped", "시간 제한")
                continue
            if "ap" not in it and rx not in candidates(fs):   # 앞에서 남긴 것으로 필요 없어짐 (예: 5GHz가 됐으면 P09는 안 함)
                rec("skipped", "앞 처방으로 필요 없어짐")
                emit("speed_result", trials[-1])
                continue
            ctx = getattr(backend, "ctx", {})
            args = dict(it["args"]) if "args" in it else engine.apply_args(rx, ctx, fs)
            if "ap" in it and (ctx.get("adapter") or {}).get("guid"):
                args["Guid"] = ctx["adapter"]["guid"]
            emit("speed_try", {"rx": rx, "key": key, "name": name, "why": it["why"]})
            peer = (fs["C02"].metrics.get("band_peer") or {}) if fs.get("C02") else {}
            where.clear()
            where.update({"ssid": it["ap"]["ssid"], "bssid": it["ap"]["bssid"]} if "ap" in it
                         else {"ssid": peer.get("ssid"), "bssid": peer.get("bssid")} if rx == "P25" else here)
            b = backend.call(rx, "backup", args, source)
            if not b.get("ok"):
                rec("failed", f"백업 실패: {b.get('error')}")
                continue
            bk = b.get("data") or {}
            if "ap" in it or rx in ("P24", "P25"):
                pinned_ap = True
            r = backend.call(rx, "apply", args, source)
            if not r.get("ok"):
                rerr = _safe_restore(rx, ctx, bk)
                rec("failed", f"적용 실패: {r.get('error')}{rerr}")
                emit("speed_result", trials[-1])
                continue
            time.sleep(SETTLE_SEC.get(rx, 3) * getattr(backend, "wait_scale", 1.0))
            new = take(f"{name} 후")
            broken = not new.get("ok") or (not metered and new.get("down_mbps") is None)
            ok, msg = (False, "적용 후 측정 실패 (연결이 끊겼을 수 있음)") if broken else better(new, best, noise, metered)
            if ok:
                best = new
                here = dict(where)
                if hasattr(backend, "wifi"):          # 남긴 처방으로 와이파이 상태가 바뀜 → 다음 후보 판단에 반영
                    fs = fs | backend.wifi()
                rec("kept", msg)
            else:
                rerr = _safe_restore(rx, ctx, bk)
                rec("reverted", f"{msg}{rerr}")
            if store:
                store.save_action(run_id, rx, approved=True, backup=bk, result=trials[-1],
                                  rolled_back=trials[-1]["result"] == "reverted")
            emit("speed_result", trials[-1])
    finally:
        # 다른 공유기에 붙어 봤으면 예외가 나더라도 '이 공유기에만' 묶인 연결을 풀어 Windows가 다시 옮겨 다닐 수 있게
        ap_tried = [t for t in trials if t["key"].startswith("AP-") and t["result"] in ("kept", "reverted")
                    or t["key"].startswith("AP-") and "적용 실패" in t.get("message", "")]
        if ap_tried or pinned_ap:
            from . import roam
            worse = ({t["key"][3:] for t in ap_tried} | {str(c2.get("bssid") or "")}) - {str(here.get("bssid") or "")}
            try:
                release = roam.release(backend, c2.get("profile") or c2.get("ssid"), here.get("bssid"), worse, emit)
                if release.get("bssid") and release["bssid"] != str(here.get("bssid") or "").lower():
                    here["bssid"] = release["bssid"]          # Windows가 다른(재 보지 않은) 공유기를 골랐으면 마지막 측정이 그곳
                    moved_by_windows = True
            except Exception:
                pass
    where.clear()
    where.update(here)
    final = (take("마지막 측정") if (any(t["result"] == "kept" for t in trials) or moved_by_windows)
             and not netdoc_cancel.requested() else best)
    rep = {
        "mode": "B", "metered": metered,
        "before": {k: base.get(k) for k in ("down_mbps", "idle_gw", "idle_ext", "load_ext", "bloat_ms", "link_mbps")},
        "after": {k: final.get(k) for k in ("down_mbps", "idle_gw", "idle_ext", "load_ext", "bloat_ms", "link_mbps")},
        "bottlenecks": necks, "plan": {"order": order, "reason": reason, "source": source},
        "kept": [t for t in trials if t["result"] == "kept"],
        "reverted": [t for t in trials if t["result"] == "reverted"],
        "trials": trials, "noise_pct": round(noise * 100, 1),
        "duration_sec": round(time.monotonic() - t0, 1),
        "data_mb": round(getattr(backend, "used_mb", 0.0), 1),
        "measurements": measurements, "release": release,
    }
    rep["faster"] = clearly_faster(rep["before"].get("down_mbps"), rep["after"].get("down_mbps"), noise)
    rep["grade"] = None
    if samples:                                  # 데이터 요금 망이라 다운로드를 안 했으면 등급 없음
        ns = names if here.get("ssid") in names else grade.places(here.get("ssid")) + names
        history = store.speeds_for(ns, grade.DAYS) if store else []
        rep["grade"] = grade.assess(here.get("ssid"), base.get("down_mbps"), final.get("down_mbps"), samples,
                                    history, ns)
    if store:
        store.save_speeds(samples, "B")
    rep["summary"] = speed_summary(rep)
    emit("speed_done", rep)
    return rep


def clearly_faster(before: float | None, after: float | None, noise: float) -> bool | None:
    """마지막 측정이 처음보다 '확실히' 빠른가 (처방을 남길 때와 같은 기준). 다운로드를 안 쟀으면 None.
    처방은 시험할 때 잰 한 번으로 남기므로, 와이파이 속도가 흔들리면 마지막 측정은 처음보다 낮을 수 있음 (10.3 → 8.8Mbps)"""
    if not before or not after:
        return None
    return after >= before * (1 + max(MIN_GAIN, noise * 1.5)) and after - before >= MIN_GAIN_MBPS


def speed_summary(rep: dict) -> str:
    b, a = rep["before"].get("down_mbps"), rep["after"].get("down_mbps")
    if rep["kept"]:
        names = ", ".join(t["name"] for t in rep["kept"])
        if b and a:
            if rep.get("faster", True):
                return f"빨라졌어요: {b:g} → {a:g}Mbps ({names})"
            how = "낮게 나왔어요" if a < b else "큰 차이가 없어요"
            return (f"시험할 때 빨라서 남긴 설정이 있지만({names}), 마지막 측정은 {b:g} → {a:g}Mbps로 {how}. "
                    "와이파이 속도는 잴 때마다 흔들려요.")
        return f"와이파이 연결이 나아졌어요 ({names})"
    if not rep["trials"] and any(n["where"] == "wifi" for n in rep["bottlenecks"]):
        return "PC 설정으로 더 빠르게 할 곳은 없어요. 와이파이 신호가 속도를 막고 있어요 (아래 참고)."
    if any(not n["fixable"] for n in rep["bottlenecks"]):
        return "PC 쪽에서는 더 빠르게 할 곳을 찾지 못했어요. 느린 곳은 아래에 적었어요."
    return "이미 이 PC가 낼 수 있는 속도에 가까워요."
