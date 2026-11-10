"""속도 등급: 이 와이파이에서 실제로 나온 속도를 기준으로 느림·보통·빠름.

절대 기준(예: 100Mbps 이상 빠름)이면 학교 와이파이처럼 회선 한계가 낮은 곳은 아무리 잘 나와도 '빠름'이 안 나온다.
와이파이 연결 속도(351Mbps 같은 값)는 무선 구간 최대치일 뿐 회선 한계가 아니다 (학교: 연결 351, 실제 최고 72).
그래서 넷닥이 이 와이파이에서 직접 잰 기록을 기준으로 삼는다.

- 기준: 최근 30일 기록 + 이번에 잰 값(다른 공유기 포함)의 상위 10% 지점 (최고값 하나는 새벽에 한 번 잘 나온 값일 수 있음)
- 같은 공유기가 이름을 나눠 내보내는 와이파이(SK_xxxx_2.4G / _5G)는 한 곳으로 본다
- 기록이 없고 이번에도 지금 공유기만 쟀으면 기준을 모르므로 등급 대신 '기록 모으는 중'
"""
from __future__ import annotations

FAST = 0.7          # 기준의 70% 이상 빠름
SLOW = 0.3          # 30% 미만 느림
PCTL = 0.9          # 기준: 상위 10% 지점
DAYS = 30
MIN_HISTORY = 3     # 지난 기록이 이만큼 있으면 이번에 지금 공유기만 쟀어도 등급을 매김

LEVELS = {"fast": "빠름", "normal": "보통", "slow": "느림"}


def reference(values: list[float]) -> float | None:
    v = sorted(x for x in values if x and x > 0)
    if not v:
        return None
    i = min(len(v) - 1, max(0, int(round(PCTL * (len(v) - 1)))))
    return v[i]


def level(down: float | None, ref: float | None) -> str | None:
    if not down or not ref:
        return None
    r = down / ref
    return "fast" if r >= FAST else "slow" if r < SLOW else "normal"


def usage(down: float | None) -> str:
    """쓰기에 충분한지 한 줄 (등급과 별개, 절대 속도)"""
    if not down:
        return ""
    if down < 5:
        return "웹은 되지만 영상이 끊길 수 있어요"
    if down < 25:
        return "영상·화상 수업 정도는 돼요"
    if down < 100:
        return "영상·화상 수업 문제없어요"
    return "큰 파일도 금방 받아요"


def places(ssid: str | None, c02_metrics: dict | None = None) -> list[str]:
    """이 와이파이와 같은 곳으로 볼 이름들 (같은 공유기의 다른 이름 와이파이 포함)"""
    out = [ssid] if ssid else []
    peer = ((c02_metrics or {}).get("band_peer") or {}).get("ssid")
    if peer and peer not in out:
        out.append(peer)
    return out


def assess(ssid: str | None, before: float | None, after: float | None, samples: list[dict],
           history: list[float], names: list[str] | None = None) -> dict:
    """samples: 이번에 잰 값 [{ssid, bssid, down_mbps}], history: 지난 기록(같은 곳)"""
    names = names or ([ssid] if ssid else [])
    today = [s["down_mbps"] for s in samples if s.get("down_mbps") and (not names or s.get("ssid") in names)]
    aps = {str(s.get("bssid") or "").lower() for s in samples if s.get("down_mbps")}
    ref = reference(history + today)
    sure = len(history) >= MIN_HISTORY or len(aps) >= 2
    g = {"ssid": ssid, "ref_mbps": round(ref, 1) if ref else None, "history": len(history), "sure": sure,
         "before": level(before, ref) if sure else None, "after": level(after, ref) if sure else None,
         "usage": usage(after)}
    g["text"] = text(g)
    return g


def text(g: dict) -> str:
    where = f"'{g['ssid']}'" if g.get("ssid") else "이 와이파이"
    if not g.get("sure"):
        return f"{where}는 처음 재는 곳이라 기록을 모으는 중이에요. 몇 번 더 재면 빠른지 느린지 알려 드릴게요."
    b, a = LEVELS.get(g.get("before") or ""), LEVELS.get(g.get("after") or "")
    if not a:
        return ""
    head = f"{where}에서 {b} → {a}" if b and b != a else f"{where}에서 {a}"
    return f"{head} (이곳에서 잘 나올 때 약 {g['ref_mbps']:g}Mbps 기준)"
