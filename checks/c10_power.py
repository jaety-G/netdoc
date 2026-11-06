"""C10 절전·드라이버: 와이파이 절전이 켜져 있는가."""
from __future__ import annotations

import re

from . import config
from .models import Finding, Status, error_finding
from .util import as_list

ID, NAME = "C10", "절전"

_ADV = {
    "mimo": re.compile(r"mimo", re.I),
    "preferred_band": re.compile(r"preferred\s*band|선호\s*대역|기본\s*설정\s*대역", re.I),
    "roaming": re.compile(r"roam|로밍", re.I),
}


def collect(env, ctx: dict) -> dict:
    a = ctx.get("adapter") or {}
    if a.get("index") is None:
        return {"collect_error": "와이파이 어댑터가 없어 절전 설정을 읽을 수 없음"}
    data = env.cmd("power", Index=a["index"]).data
    return data | {"driver": {"desc": a.get("desc"), "version": a.get("driver_version"), "date": a.get("driver_date")}}


def judge(raw: dict) -> Finding:
    plan = raw.get("plan") or {}
    ac, dc = plan.get("ac"), plan.get("dc")
    on_ac = raw.get("on_ac")
    if on_ac is None:
        on_ac = True
    if ac is None and dc is None and not raw.get("allow_turn_off"):
        return error_finding(ID, NAME, "; ".join(map(str, as_list(raw.get("errors")))) or "절전 설정 읽기 실패")

    adv = {}
    for p in as_list(raw.get("advanced")):
        for key, rx in _ADV.items():
            if key not in adv and (rx.search(str(p.get("name", ""))) or rx.search(str(p.get("keyword", "")))):
                adv[key] = p.get("value")
    source = "ac" if on_ac else "dc"
    cur = ac if on_ac else dc
    drv = raw.get("driver") or {}
    m = {"plan_ac": ac, "plan_dc": dc, "on_ac": on_ac, "current": cur,
         "allow_turn_off": raw.get("allow_turn_off"), **adv,
         "driver_version": drv.get("version"), "driver_date": drv.get("date")}
    src_ko = "전원 연결" if on_ac else "배터리"
    level_ko = config.POWER_LEVEL_KO.get(cur, "알 수 없음") if cur is not None else "알 수 없음"
    ev = (f"전원 옵션 무선 절전: 전원 연결 {config.POWER_LEVEL_KO.get(ac, ac)}, 배터리 {config.POWER_LEVEL_KO.get(dc, dc)}"
          f" / 장치 끄기 허용 {raw.get('allow_turn_off') or '?'}"
          + (f" / MIMO 절전 {adv['mimo']}" if adv.get("mimo") else "")
          + (f" / 선호 대역 {adv['preferred_band']}" if adv.get("preferred_band") else "")
          + (f" / 드라이버 {drv.get('version')} ({drv.get('date')})" if drv.get("version") else ""))
    if cur is not None and cur >= config.POWER_SAVE_WARN[source]:
        return Finding(ID, NAME, Status.WARNING, f"와이파이 절전 켜짐 ({src_ko}, {level_ko})", evidence=ev, metrics=m)
    return Finding(ID, NAME, Status.NORMAL, f"꺼짐 ({src_ko}, {level_ko})", evidence=ev, metrics=m)
