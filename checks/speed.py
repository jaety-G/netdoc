"""B 모드 속도 측정 해석: speed.ps1 원자료 → 다운로드 속도, 대기·다운로드 중 지연, 백그라운드 전송, 데이터 요금 망.

- 다운로드 속도: 처음 1초(TCP가 속도를 올리는 구간)를 빼고 계산. 1.5초 안에 끝난 빠른 회선은 전체로 계산
- 다운로드 중 지연 증가(bloat): 회선이 꽉 찼을 때 공유기 대기열이 쌓이는 정도. 크면 화상 통화·게임이 끊김
- 백그라운드: 측정 전 3초 동안 넷닥이 아무것도 안 받는데 어댑터에 오간 양 (업데이트·동기화가 회선을 쓰는 중)
"""
from __future__ import annotations

import statistics

from gateway import Gateway

SLOW_START_MS = 1000
METERED = {"Fixed", "Variable"}      # Windows 연결 비용: Unrestricted(무제한) 외에는 데이터 요금 망 (휴대폰 핫스팟 등)


def _lat(pings: list, tag: str, phase: str) -> dict:
    xs = [p for p in pings or [] if len(p) >= 4 and p[1] == tag and p[3] == phase]
    ok = [p[2] for p in xs if p[2] is not None and p[2] >= 0]
    if not xs:
        return {"n": 0, "median_ms": None, "jitter_ms": None, "loss_pct": None}
    jit = statistics.mean(abs(a - b) for a, b in zip(ok, ok[1:])) if len(ok) >= 2 else 0.0
    return {"n": len(xs), "median_ms": round(statistics.median(ok), 1) if ok else None,
            "jitter_ms": round(jit, 1), "loss_pct": round(100 * (len(xs) - len(ok)) / len(xs), 1)}


def throughput_mbps(samples: list) -> float | None:
    pts = [(int(t), int(b)) for t, b in samples or [] if t is not None]
    if len(pts) < 2:
        return None
    t_end, b_end = pts[-1]
    if t_end <= 0 or b_end <= 0:
        return None
    if t_end < SLOW_START_MS * 1.5:
        t0, b0 = 0, 0
    else:
        t0, b0 = next(((t, b) for t, b in pts if t >= SLOW_START_MS), pts[0])
    if t_end <= t0:
        return None
    return round((b_end - b0) * 8 / ((t_end - t0) / 1000) / 1e6, 1)


def analyze(raw: dict) -> dict:
    pings = raw.get("pings") or []
    idle = raw.get("idle") or {}
    load = raw.get("load") or {}
    cost = raw.get("cost") or {}
    sec = (idle.get("ms") or 0) / 1000
    bg = None
    if idle.get("rx_bytes") is not None and sec > 0:
        bg = {"rx_mbps": round(idle["rx_bytes"] * 8 / sec / 1e6, 2), "tx_mbps": round(idle["tx_bytes"] * 8 / sec / 1e6, 2)}
    m = {
        "ok": bool(raw.get("ok")),
        "down_mbps": throughput_mbps(load.get("samples")) if load else None,
        "bytes": load.get("bytes") if load else 0,
        "idle_gw": _lat(pings, "g", "idle"), "idle_ext": _lat(pings, "e", "idle"),
        "load_gw": _lat(pings, "g", "load"), "load_ext": _lat(pings, "e", "load"),
        "background": bg,
        "metered": cost.get("type") in METERED or bool(cost.get("roaming")) or bool(cost.get("over_limit")),
        "cost_type": cost.get("type"),
        "errors": list(raw.get("errors") or []) + list(load.get("errors") or []),
        "gateway": raw.get("gateway"),
        # 시간 분석용 (11/9: 측정 한 번이 8초 제한인데 실제로는 약 24초 → 어디서 걸리는지 기록)
        "script_ms": raw.get("ms"), "idle_ms": (raw.get("idle") or {}).get("ms"), "load_ms": load.get("ms"),
    }
    a, b = m["idle_ext"]["median_ms"], m["load_ext"]["median_ms"]
    m["bloat_ms"] = round(b - a, 1) if a is not None and b is not None else None
    return m


def measure(gw: Gateway | None = None, *, max_mb: int = 25, seconds: int = 8, streams: int = 4,
            gateway_ip: str | None = None, index: int | None = None) -> dict:
    """실제 측정 (Windows). 반환: analyze() 결과 + raw"""
    gw = gw or Gateway()
    args = {"MaxMB": max_mb, "Seconds": seconds, "Streams": streams}
    if gateway_ip:
        args["Gateway"] = gateway_ip
    if index is not None:
        args["Index"] = index
    raw = gw.run("speed", **args).data or {}
    return analyze(raw) | {"raw": raw}


def median_of(ms: list[dict], key: str) -> float | None:
    xs = [m[key] for m in ms if m.get(key) is not None]
    return round(statistics.median(xs), 1) if xs else None
