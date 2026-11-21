"""연결 품질: 공유기(기본 게이트웨이)에 짧게 10번 응답을 보내 지연·흔들림·손실을 잰다 (약 2초, 데이터 거의 안 씀).

'안 끊기게'의 기준은 속도보다 이것이다. 화상 수업·회의가 끊기는 건 대개 손실과 지연이 튈 때 (11/9~11/12 실측:
신호 세기로는 속도도 안정성도 맞히지 못함). 속도는 '빠르게'를 부탁받았을 때만 10MB로 잰다.
"""
from __future__ import annotations

import math
import statistics

# 나쁨 기준 (하나라도 넘으면 나쁨). 화상 회의 권장치(지연 150ms, 흔들림 30~50ms, 손실 1~3%)보다 공유기 구간은 훨씬 짧아야 정상
BAD_LOSS = 0.2
BAD_RTT_MS = 150
BAD_JITTER_MS = 60
# 좋음 기준 (모두 만족)
GOOD_LOSS = 0.0
GOOD_RTT_MS = 40
GOOD_JITTER_MS = 25

GOALS = ("stable", "fast", "low_latency")
GOAL_KO = {"stable": "안정", "fast": "속도", "low_latency": "지연"}


def summarize_ping(d: dict | None) -> dict:
    """ping.ps1 결과 → {connected, rtt_ms(중앙값), jitter_ms(이웃 차이 평균), loss(0~1), sent}"""
    d = d or {}
    sent = int(d.get("sent") or 0)
    rtts = [int(x) for x in (d.get("rtts") or []) if x is not None]
    if not d.get("target") or sent == 0:
        return {"connected": False, "rtt_ms": None, "jitter_ms": None, "loss": 1.0, "sent": sent,
                "error": d.get("error") or "공유기 주소 없음"}
    loss = round(1 - len(rtts) / sent, 2)
    rtt = round(statistics.median(rtts), 1) if rtts else None
    jit = round(sum(abs(a - b) for a, b in zip(rtts, rtts[1:])) / (len(rtts) - 1), 1) if len(rtts) > 1 else 0.0
    return {"connected": True, "rtt_ms": rtt, "jitter_ms": jit, "loss": loss, "sent": sent}


def state(q: dict) -> str:
    """끊김 / 나쁨 / 보통 / 좋음"""
    if not q.get("connected") or q.get("loss", 1.0) >= 0.99:
        return "끊김"
    if q["loss"] >= BAD_LOSS or (q.get("rtt_ms") or 0) >= BAD_RTT_MS or (q.get("jitter_ms") or 0) >= BAD_JITTER_MS:
        return "나쁨"
    if q["loss"] <= GOOD_LOSS and (q.get("rtt_ms") or 0) <= GOOD_RTT_MS and (q.get("jitter_ms") or 0) <= GOOD_JITTER_MS:
        return "좋음"
    return "보통"


def is_bad(q: dict, goal: str = "stable", strict: bool = False) -> bool:
    """옮길지 생각해 볼 만큼 나쁜가. strict(절대 안 끊기게)면 '보통'의 손실도 나쁨으로"""
    s = state(q)
    if s in ("끊김", "나쁨"):
        return True
    if strict and s == "보통" and q.get("loss", 0) > 0:
        return True
    return False


def reward(q: dict, goal: str = "stable", down_mbps: float | None = None) -> float:
    """학습 점수 0~1. 안정: 손실·지연·흔들림이 적을수록, 속도: 다운로드가 빠를수록 (40Mbps면 약 0.63)"""
    if not q.get("connected"):
        return 0.0
    if goal == "fast":
        if down_mbps is None:
            return max(0.0, 0.5 - q.get("loss", 0))       # 못 쟀으면 중간쯤 (손실이 있으면 낮게)
        return round(1 - math.exp(-max(0.0, down_mbps) / 40.0), 3)
    rtt = q.get("rtt_ms") or 0
    jit = q.get("jitter_ms") or 0
    r = 1.0 - q.get("loss", 0) * 3 - max(0.0, rtt - 20) / 200 - max(0.0, jit - 10) / 100
    return round(min(1.0, max(0.0, r)), 3)


def text(q: dict) -> str:
    """'좋음 (지연 4ms, 손실 0%)' 같은 짧은 설명"""
    s = state(q)
    if s == "끊김":
        return "끊김"
    parts = [f"지연 {q['rtt_ms']:.0f}ms" if q.get("rtt_ms") is not None else "",
             f"손실 {q['loss'] * 100:.0f}%"]
    return f"{s} (" + ", ".join(p for p in parts if p) + ")"
