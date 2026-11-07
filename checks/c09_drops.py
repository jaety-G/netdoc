"""C09 끊김 기록: 최근 3일 와이파이 이벤트에서 비정상 끊김·연결 실패를 센다.

정상 끊김으로 빼는 것: 사용자가 끊음, 절전·종료 전후, 다른 와이파이로 이동.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from . import config
from .models import Finding, Status, error_finding
from .util import as_list, parse_time

ID, NAME = "C09", "끊김 기록"

_USER_RE = re.compile(r"사용자|by the user|user (initiated|requested)|disconnected by user", re.I)


# 기준 정보가 필요 없고 가장 오래 걸리는 명령 (이벤트 로그 3일치): 기준 정보 수집과 동시에 시작
PREFETCH = (("wlanlog", {"Days": config.LOG_DAYS}),)


def collect(env, ctx: dict) -> dict:
    return env.cmd("wlanlog", Days=config.LOG_DAYS).data


def _now(raw: dict) -> datetime | None:
    """기록을 읽은 시각 = since + days (PC 시계 기준)"""
    since = parse_time(raw.get("since") or "")
    return since + timedelta(days=raw.get("days", config.LOG_DAYS)) if since else None


def classify(raw: dict) -> dict:
    wlan = [e | {"_t": parse_time(e.get("t"))} for e in as_list(raw.get("wlan"))]
    power = [(parse_time(p.get("t")), p.get("kind")) for p in as_list(raw.get("power"))]
    power = [(t, k) for t, k in power if t]
    # 미래 날짜 기록은 버린다: PC 시계를 앞당겼던 동안 남은 기록 (실제 검증 F16: 2027-12-11 학교 연결 기록이
    # '가장 최근 연결'로 잡혀 집에서 학교 와이파이 기준으로 판정됨)
    now = _now(raw)
    future = 0
    if now:
        cut = now + timedelta(minutes=10)
        future = sum(1 for e in wlan if e["_t"] and e["_t"] > cut)
        wlan = [e for e in wlan if not (e["_t"] and e["_t"] > cut)]
        power = [(t, k) for t, k in power if t <= cut]
    wlan.sort(key=lambda e: e["_t"] or datetime.min.replace(tzinfo=(now.tzinfo if now else None)))
    sleeps = [t for t, k in power if k in ("sleep", "shutdown")]
    resumes = [t for t, k in power if k in ("resume", "boot")]

    drops, normal, fails = [], [], []
    last_fail: dict[str, datetime] = {}
    for i, e in enumerate(wlan):
        t = e["_t"]
        if not t:
            continue
        if e.get("id") == 8003:
            reason = e.get("reason") or ""
            kind = None
            if _USER_RE.search(reason):
                kind = "사용자"
            elif any(abs((t - s).total_seconds()) <= config.POWER_NEAR_SEC for s in sleeps):
                kind = "절전·종료"
            else:
                nxt = next((x for x in wlan[i + 1:] if x.get("id") == 8001 and x["_t"]), None)
                if (nxt and nxt.get("ssid") and nxt.get("ssid") != e.get("ssid")
                        and (nxt["_t"] - t).total_seconds() <= config.ROAM_SEC):
                    kind = "다른 와이파이로 이동"
            if kind:
                normal.append({"t": e.get("t"), "kind": kind})
                continue
            after_resume = any(0 <= (t - r).total_seconds() <= config.RESUME_AFTER_SEC for r in resumes)
            drops.append({"t": e.get("t"), "ssid": e.get("ssid"), "reason": reason[:120],
                          "code": e.get("code"), "after_resume": after_resume})
        elif e.get("id") == 8002:
            ssid = e.get("ssid") or ""
            prev = last_fail.get(ssid)
            last_fail[ssid] = t
            if prev and (t - prev).total_seconds() <= config.FAIL_DEDUPE_SEC:
                continue
            fails.append({"t": e.get("t"), "ssid": ssid, "reason": (e.get("reason") or "")[:120]})
    # 현재 와이파이 = 가장 최근에 연결에 성공한 SSID. 그 SSID의 기록만 판정하고 나머지는 참고용.
    connected = [e for e in wlan if e.get("id") == 8001 and e.get("ssid")]
    current = connected[-1]["ssid"] if connected else None

    def _is_current(item: dict) -> bool:
        return current is None or not item.get("ssid") or item.get("ssid") == current

    other_drops = [d for d in drops if not _is_current(d)]
    other_fails = [f for f in fails if not _is_current(f)]
    drops = [d for d in drops if _is_current(d)]
    fails = [f for f in fails if _is_current(f)]
    return {"drops": drops, "fails": fails, "normal": normal, "current_ssid": current,
            "other_drops": other_drops, "other_fails": other_fails, "future_ignored": future}


def judge(raw: dict) -> Finding:
    errs = as_list(raw.get("errors"))
    if errs and not as_list(raw.get("wlan")) and any("wlan" in str(x) for x in errs):
        return error_finding(ID, NAME, "; ".join(map(str, errs)))
    c = classify(raw)
    drops, fails = c["drops"], c["fails"]
    total = len(drops) + len(fails)
    after = sum(1 for d in drops if d["after_resume"])
    reasons: dict[str, int] = {}
    for d in drops:
        key = d["reason"] or "사유 없음"
        reasons[key] = reasons.get(key, 0) + 1
    top = sorted(reasons.items(), key=lambda kv: -kv[1])[:3]
    other = len(c["other_drops"]) + len(c["other_fails"])
    m = {"abnormal": total, "drops": len(drops), "fails": len(fails), "after_resume": after,
         "normal_excluded": len(c["normal"]), "days": raw.get("days", config.LOG_DAYS),
         "top_reasons": [{"reason": r, "count": n} for r, n in top],
         "current_ssid": c["current_ssid"], "other_abnormal": other, "future_ignored": c["future_ignored"]}
    days = m["days"]
    where = f" ('{c['current_ssid']}' 기준)" if c["current_ssid"] else ""
    summary = f"최근 {days}일 비정상 끊김 {len(drops)}회, 연결 실패 {len(fails)}회{where}"
    if drops and after * 2 >= len(drops):
        summary += ", 대부분 절전 해제 직후"
    ev = (f"정상 끊김 {len(c['normal'])}회는 제외(사용자·절전·이동). "
          + (f"주요 사유: {'; '.join(f'{r} {n}회' for r, n in top)}. " if top else ""))
    if other:
        ev += f"다른 와이파이 기록 {other}회는 참고만 하고 판정에서는 뺌. "
    if c["future_ignored"]:
        ev += f"PC 시계가 틀렸던 동안 남은 미래 날짜 기록 {c['future_ignored']}개는 뺌."
    ev = ev.strip()
    if total >= config.DROPS_PROBLEM:
        status = Status.PROBLEM
    elif total >= config.DROPS_WARN:
        status = Status.WARNING
    else:
        status = Status.NORMAL
    return Finding(ID, NAME, status, summary, evidence=ev.strip(), metrics=m)
