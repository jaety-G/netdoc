"""강의실별 공유기 학습 (밴딧, 톰슨 샘플링). 순수 파이썬, 학습 데이터는 이 노트북의 기록뿐.

강의실 하나 = 슬롯머신 여러 대(공유기)가 있는 방. 연결할 때마다 그 공유기가 얼마나 좋았는지(0~1점, assist/quality.py)를
기록하고, 공유기마다 '좋을 확률'을 베타 분포로 둔다.
- 고를 때: 분포에서 하나씩 뽑아 가장 큰 공유기 (톰슨 샘플링). 덜 재 본 공유기도 가끔 뽑혀 저절로 시험된다
- 꼭 안 끊겨야 할 때(explore=False): 시험하지 않고 확실히 좋았던 공유기 (평균에서 불확실한 만큼 뺀 값)
- 기록은 날짜와 관계없이 같은 무게 (11/25: 반감기를 뺌. 대회 전 데이터는 1~2주 치이고, 팀원 데이터를 한 번에 넣을 때
  먼저 모은 날이 덜 믿어지지 않게. 120일 지난 기록은 db.prune이 지움)
- 같은 시간대(오전·오후·저녁) 기록을 더 믿음: 같은 공유기가 시간대에 따라 5.4~247.9Mbps (11/12 실측)
- 기록이 없는 공유기는 신호 세기로 아주 약하게 시작 (신호로 속도는 못 맞히지만, 너무 약하면 끊기기 쉬움)

설정값(시간대 가중, 시험 정도)은 공개 데이터로 만든 가상 캠퍼스에서 미리 맞춘다 (eval/bandit_sim.py).
"""
from __future__ import annotations

import math
import random
from datetime import datetime

OTHER_PERIOD_WEIGHT = 0.5
MIN_QUALITY = 25            # 이보다 약한 공유기는 후보에서 뺌
WEAK_QUALITY = 45           # 기록이 없으면 이보다 약한 공유기는 시험하지 않음
PRIOR_STRENGTH = 1.0        # 신호로 정하는 처음 믿음의 크기 (관측 1번어치)
SAFE_PENALTY = 0.35         # explore=False일 때 불확실성에 매기는 벌점
BAND_BONUS = 15             # 기록이 없을 때 5·6GHz는 신호 +15%로 시작 (11/25: 같은 신호면 5GHz가 빨랐음, 수집 기준과 같음)


def period_of(t: datetime) -> str:
    h = t.hour
    return "오전" if h < 12 else ("오후" if h < 18 else "저녁")


def weight(obs: dict, now: datetime, period: str | None, decay_days: float | None = None) -> float:
    w = float(obs.get("weight", 1.0))
    if period and obs.get("period") and obs["period"] != period:
        w *= OTHER_PERIOD_WEIGHT
    if decay_days and decay_days > 0 and obs.get("created_at"):
        try:
            age = max(0.0, (now - datetime.fromisoformat(str(obs["created_at"]))).total_seconds() / 86400.0)
            w *= 0.5 ** (age / decay_days)
        except Exception:
            pass
    return w


def speed_ref(obs: list[dict]) -> float | None:
    """속도 기준: 이 강의실에서 속도 평균이 가장 높은 공유기의 평균 (Mbps). 잰 속도가 없으면 None"""
    per_ap: dict[str, list[float]] = {}
    for o in obs:
        if o.get("goal") == "fast" and o.get("down_mbps") is not None:
            per_ap.setdefault(str(o["bssid"]).lower(), []).append(float(o["down_mbps"]))
    return max((sum(v) / len(v) for v in per_ap.values()), default=None) or None


def fast_reward(o: dict, ref: float | None) -> float:
    """속도 점수 = 그 강의실에서 가장 빠른 공유기 평균 대비 비율 (11/25). 학교 와이파이는 다 100Mbps를 넘어
    1 - e^(-속도/40) 식으로는 200과 350Mbps가 0.99로 같아짐. 속도를 못 잰 옛 기록은 저장된 점수 그대로"""
    if ref and o.get("down_mbps") is not None:
        return min(1.0, max(0.0, float(o["down_mbps"]) / ref))
    return float(o["reward"])


def posterior(obs: list[dict], goal: str, now: datetime, quality: dict[str, int] | None = None,
              decay_days: float | None = None) -> dict[str, dict]:
    """{bssid: {a, b, n(가중 관측 수), raw(실제 관측 수), mean}}. quality: 지금 신호 (기록이 없을 때 처음 믿음)
    low_latency는 전용 기록을 우선 쓰고, 전용 기록이 없는 공유기는 stable 기록을 보조(0.5 가중)로 참고한다."""
    per = period_of(now)
    ref = speed_ref(obs) if goal == "fast" else None
    out: dict[str, dict] = {}
    for b, q in (quality or {}).items():
        p = max(0.05, min(0.95, q / 100)) * PRIOR_STRENGTH
        out[b] = {"a": 1.0 + p, "b": 1.0 + (PRIOR_STRENGTH - p), "n": 0.0, "raw": 0}
    has_ll = {str(o["bssid"]).lower() for o in obs if o.get("goal") == "low_latency"} if goal == "low_latency" else set()
    for o in obs:
        og = o.get("goal", "stable")
        b = str(o["bssid"]).lower()
        scale = 1.0
        if og != goal:
            if goal == "low_latency" and og == "stable" and b not in has_ll:
                scale = 0.5
            else:
                continue
        e = out.setdefault(b, {"a": 1.5, "b": 1.5, "n": 0.0, "raw": 0})
        w = weight(o, now, per, decay_days=decay_days) * scale
        r = fast_reward(o, ref) if goal == "fast" else float(o["reward"])
        r = min(1.0, max(0.0, r))
        e["a"] += w * r
        e["b"] += w * (1 - r)
        e["n"] += w
        e["raw"] += 1
    for e in out.values():
        e["mean"] = round(e["a"] / (e["a"] + e["b"]), 3)
    return out


def rank(obs: list[dict], visible: list[dict], goal: str = "stable", now: datetime | None = None,
         rng: random.Random | None = None, explore: bool = True, decay_days: float | None = None) -> list[dict]:
    """지금 보이고 연결할 수 있는 공유기만 순위로. visible: [{bssid, ssid, quality, ...}] (assist/net.py)
    반환: visible 항목 + {mean, n, raw, score}. score 큰 순서"""
    now = now or datetime.now()
    rng = rng or random.Random()
    cands = [a for a in visible if (a.get("connectable") or a.get("current")) and int(a.get("quality") or 0) >= MIN_QUALITY]
    # 신호가 약한 공유기(45% 미만)는 이 강의실 기록이 없으면 후보에서 뺌 (더 센 후보가 있을 때만): 처음 온 강의실에서
    # 옆 강의실 공유기를 '시험'하느라 약한 신호에 붙지 않게
    known = {str(o["bssid"]).lower() for o in obs}
    strong = [a for a in cands if int(a.get("quality") or 0) >= WEAK_QUALITY or str(a["bssid"]).lower() in known]
    if strong:
        cands = strong
    def prior_q(a: dict) -> int:
        q = int(a.get("quality") or 0)
        return min(100, q + BAND_BONUS) if str(a.get("band") or "").startswith(("5", "6")) else q
    post = posterior(obs, goal, now, {str(a["bssid"]).lower(): prior_q(a) for a in cands}, decay_days=decay_days)
    out = []
    for a in cands:
        e = post[str(a["bssid"]).lower()]
        if explore:
            score = rng.betavariate(e["a"], e["b"])
        else:
            score = e["mean"] - SAFE_PENALTY / math.sqrt(e["n"] + 1)
        out.append(dict(a, mean=e["mean"], n=round(e["n"], 2), raw=e["raw"], score=round(score, 3)))
    out.sort(key=lambda x: -x["score"])
    return out


def why(top: dict, goal: str) -> str:
    """고른 이유 한 줄 (숫자는 기록에서 온 것만)"""
    if not top.get("raw"):
        return "아직 이 강의실 기록이 없어 5GHz와 신호가 센 공유기부터 시험해요"
    label = {"fast": "속도", "low_latency": "지연"}.get(goal, "안정")
    return f"이 강의실 기록 {top['raw']}번 중 {label} 점수 평균 {top['mean'] * 100:.0f}점"
