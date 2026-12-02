"""연결 품질: 공유기(기본 게이트웨이)에 짧게 10번 응답을 보내 지연·흔들림·손실을 잰다 (약 2초, 데이터 거의 안 씀).

'안 끊기게'의 기준은 속도보다 이것이다. 화상 수업·회의가 끊기는 건 대개 손실과 지연이 튈 때 (11/9~11/12 실측:
신호 세기로는 속도도 안정성도 맞히지 못함). 속도는 '빠르게'를 부탁받았을 때만 10MB로 잰다.
"""
from __future__ import annotations

import math
import statistics

# 기준 (11/26 다시 정함): 화상 회의 권장치(ITU-T G.114 latency 150ms 등)는 인터넷 끝까지의 값이라 공유기 구간에 맞지 않아,
# 직접 잰 공유기 구간 값으로 정함 (campus_data/wifi_log.csv, 아리관301호 11/26, 공유기 8개, 성공 틱 435개).
#   latency(RTT): 중간값 4ms, 상위 75% 15ms, 90% 48ms / jitter: 중간값 6.5ms, 75% 25.5ms, 90% 72.5ms
#   좋음 = 잰 값의 좋은 쪽 75% 안 (모두 만족), 나쁨 = 나쁜 쪽 10% (하나라도 넘으면)
# packet loss: 0이 아닌 틱이 8개뿐(1.8%)이라 데이터로 정할 수 없어 예전 값 유지. 넷닥 측정은 ping 10번이라 20% = 2번 놓침,
#   지키기는 나쁨이 2번 연속일 때만 옮김 (runner). 데이터가 쌓이면 다시 볼 것
BAD_LOSS = 0.2
BAD_RTT_MS = 50
BAD_JITTER_MS = 70
GOOD_LOSS = 0.0
GOOD_RTT_MS = 15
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
    """옮길지 생각해 볼 만큼 나쁜가. strict(절대 안 끊기게)면 '보통'의 손실도 나쁨으로, low_latency면 지연·jitter 기준을 더 엄격하게"""
    s = state(q)
    if s in ("끊김", "나쁨"):
        return True
    if goal == "low_latency" and ((q.get("rtt_ms") or 0) >= 35 or (q.get("jitter_ms") or 0) >= 50):
        return True
    if strict and s == "보통" and q.get("loss", 0) > 0:
        return True
    return False


def reward(q: dict, goal: str = "stable", down_mbps: float | None = None) -> float:
    """학습 점수 0~1. 안정: 손실·지연·흔들림, 지연(low_latency): latency·jitter 가중 강화, 속도: 다운로드 기준"""
    if not q.get("connected"):
        return 0.0
    if goal == "fast":
        if down_mbps is None:
            return max(0.0, 0.5 - q.get("loss", 0))       # 못 쟀으면 중간쯤 (손실이 있으면 낮게)
        return round(1 - math.exp(-max(0.0, down_mbps) / 40.0), 3)
    rtt = q.get("rtt_ms") or 0
    jit = q.get("jitter_ms") or 0
    if goal == "low_latency":
        # 게임·실시간 화상용: latency(10~30ms)·jitter(15~40ms)에 더 높은 벌점을 둠
        r = (1.0 - q.get("loss", 0) / BAD_LOSS * 0.5
             - max(0.0, rtt - 10.0) / 20.0 * 0.6
             - max(0.0, jit - 15.0) / 25.0 * 0.5)
        return round(min(1.0, max(0.0, r)), 3)
    # 안정 점수 (11/26): '좋음' 기준까지는 깎지 않고, 하나가 '나쁨' 기준에 닿으면 그것만으로 0.5 깎임 (기준 사이는 직선)
    r = (1.0 - q.get("loss", 0) / BAD_LOSS * 0.5
         - max(0.0, rtt - GOOD_RTT_MS) / (BAD_RTT_MS - GOOD_RTT_MS) * 0.5
         - max(0.0, jit - GOOD_JITTER_MS) / (BAD_JITTER_MS - GOOD_JITTER_MS) * 0.5)
    return round(min(1.0, max(0.0, r)), 3)


def text(q: dict) -> str:
    """'좋음 (지연 4ms, 손실 0%)' 같은 짧은 설명"""
    s = state(q)
    if s == "끊김":
        return "끊김"
    parts = [f"지연 {q['rtt_ms']:.0f}ms" if q.get("rtt_ms") is not None else "",
             f"손실 {q['loss'] * 100:.0f}%"]
    return f"{s} (" + ", ".join(p for p in parts if p) + ")"
