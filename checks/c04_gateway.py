"""C04 게이트웨이 ping: 노트북 ↔ 공유기 구간."""
from . import config
from .models import Finding, Status
from .util import clean_list, fmt_pct, loss_level, ping_stats

ID, NAME = "C04", "게이트웨이 ping"


def _ping_args(target: str, count: int = config.PING_COUNT) -> dict:
    return {"Target": target, "Count": count, "IntervalMs": config.PING_INTERVAL_MS,
            "TimeoutMs": config.PING_TIMEOUT_MS, "EarlyStopAfter": config.PING_EARLY_STOP}


def _auto_args() -> dict:
    a = _ping_args("")
    a.pop("Target")
    return a | {"AutoGateway": 1}


# 게이트웨이 주소를 스크립트가 직접 찾아 기준 정보 수집과 동시에 ping 시작 (실제 PC 11/9: 기준 정보 11초를 기다린 뒤
# 11초 ping → 동시에 하면 약 11초 절약). 기준 정보의 게이트웨이와 다르면(VPN 등) 그 주소로 다시 잰다.
PREFETCH = (("ping_gw", _auto_args()),)


def collect(env, ctx: dict) -> dict:
    gws = [g for g in clean_list((ctx.get("ip") or {}).get("gateways")) if g != "0.0.0.0"]
    early = env.take("ping_gw", **_auto_args()) if hasattr(env, "take") else None
    if not gws:
        return {"gateway": None, "ping": None}
    data = early.data if early is not None else None
    if isinstance(data, dict) and data.get("target") == gws[0] and data.get("sent"):
        return {"gateway": gws[0], "ping": data, "early": True}
    return {"gateway": gws[0], "ping": env.cmd("ping", **_ping_args(gws[0])).data}


def ping_finding(check_id: str, name: str, target: str, st: dict, extra: str = "") -> Finding:
    level = loss_level(st["loss_pct"])
    status = Status(level)
    if st["received"] == 0:
        summary = f"손실 100%{extra}"
    else:
        summary = f"손실 {fmt_pct(st['loss_pct'])}, 평균 지연 {st['avg_ms']}ms{extra}"
    ev = (f"{target}로 {st['sent']}회 중 {st['received']}회 응답"
          + (f", 지연 최소 {st['min_ms']} / 평균 {st['avg_ms']} / 최대 {st['max_ms']}ms" if st["avg_ms"] is not None else "")
          + (" (처음 10회 전부 실패해 중단)" if st.get("stopped_early") else ""))
    return Finding(check_id, name, status, summary, evidence=ev, metrics=st | {"target": target})


def judge(raw: dict) -> Finding:
    gw = raw.get("gateway")
    if not gw:
        return Finding(ID, NAME, Status.PROBLEM, "게이트웨이 주소 없음 (검사 불가)",
                       evidence="기본 경로(0.0.0.0/0)가 없음", metrics={"target": None, "loss_pct": 100.0})
    st = ping_stats(raw.get("ping"))
    f = ping_finding(ID, NAME, gw, st)
    statuses = (raw.get("ping") or {}).get("statuses") or {}
    if statuses:
        f.evidence += f", 실패 유형 {statuses}"
    return f
