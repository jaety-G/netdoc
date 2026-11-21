"""캠퍼스 와이파이 지도 (안양대): 장소마다 기록 → 지금 어디쯤인지 추정 → 어디로 가면 더 잘 터지는지 AI가 추천.

기록: 사용자가 장소 이름(예: '아리관 3층 열람실')을 적고 누르면, 주변 공유기를 새로 스캔하고(공유기 주소별 신호),
      지금 공유기에서 10MB를 받아 속도를 잰다. 직접 모은 데이터라 외부로 나가지 않는다 (SQLite places 표).
위치 추정: 지금 보이는 공유기와 신호를 기록과 견준다 (와이파이 지문, 가중 자카드 유사도). AI보다 계산이 정확하고 빠르다.
추천: 장소별 속도·신호·기록 수·시간대를 AI에게 주고 '지금 위치에서 어디로 가면 좋은지'를 고르게 한다.
      AI는 기록에 있는 장소 이름만 고를 수 있고, 실패하면 규칙(가장 빠른 곳)으로.
"""
from __future__ import annotations

import json
import statistics
from datetime import datetime
from typing import Callable

SCHOOL_SSIDS = ("ANYANG_UNIV",)
MIN_QUALITY = 20            # 이보다 약한 공유기는 지문에서 뺌 (자리마다 들쭉날쭉)
KNOWN_SIM = 0.25            # 이보다 덜 닮으면 '기록이 없는 곳'
NEAR_SIM = 0.08             # 공유기가 조금이라도 겹치면 가까운 곳으로 봄


def fingerprint(scan: dict | None) -> dict[str, int]:
    """주변 공유기 목록 → {공유기 주소: 신호%} (같은 주소가 여러 번이면 센 쪽)"""
    out: dict[str, int] = {}
    for b in (scan or {}).get("bss") or []:
        k = str(b.get("bssid") or "").lower()
        q = int(b.get("quality") or 0)
        if k and q >= MIN_QUALITY:
            out[k] = max(out.get(k, 0), q)
    return out


def nearby(scan: dict | None, current_bssid: str | None = None, limit: int = 15,
           names: dict[str, str] | None = None) -> list[dict]:
    """주변 공유기 목록 (지금 공유기 먼저, 나머지는 센 순서, 같은 주소는 한 번)
    [{bssid, ssid, quality, band, channel, name, label, current}]
    name: 공유기가 스스로 알린 이름, label: 화면에 쓸 이름 (알린 이름 → 장소 별명 → 없음)"""
    from checks.c02_wifi import band_of, channel_of
    from . import apinfo
    cur = str(current_bssid or "").lower()
    saved = {str(p) for p in ((scan or {}).get("profiles") or [])}
    seen: dict[str, dict] = {}
    for b in (scan or {}).get("bss") or []:
        k = str(b.get("bssid") or "").lower()
        if not k:
            continue
        q = int(b.get("quality") or 0)
        if k not in seen or q > seen[k]["quality"]:
            ann = apinfo.parse_ies(b.get("ies"))["name"]
            seen[k] = {"bssid": k, "ssid": b.get("ssid") or "", "quality": q, "band": band_of(b.get("freq_khz")),
                       "channel": b.get("channel") or channel_of(b.get("freq_khz")), "name": ann,
                       "label": apinfo.name_of(k, names or {}, ann), "current": k == cur,
                       "connectable": bool(b.get("ssid")) and b.get("ssid") in saved}
    out = sorted(seen.values(), key=lambda x: (not x["current"], -x["quality"]))
    return out[:limit] if limit else out


def connectable(near: list[dict]) -> list[dict]:
    """이 PC가 연결할 수 있는 와이파이만 (저장된 와이파이 이름과 같은 SSID, 지금 공유기 포함)"""
    return [a for a in near if a["current"] or a.get("connectable")]


def aps_info(near: list[dict]) -> dict:
    """기록에 남길 주변 공유기 정보 {bssid: {ssid, name, band, channel, quality}}"""
    return {a["bssid"]: {k: a.get(k) for k in ("ssid", "name", "band", "channel", "quality")} for a in near}


def similarity(a: dict[str, int], b: dict[str, int]) -> float:
    """가중 자카드: 겹치는 공유기의 신호가 비슷할수록 1에 가깝고, 하나도 안 겹치면 0"""
    keys = set(a) | set(b)
    if not keys:
        return 0.0
    top = sum(min(a.get(k, 0), b.get(k, 0)) for k in keys)
    bot = sum(max(a.get(k, 0), b.get(k, 0)) for k in keys)
    return round(top / bot, 3) if bot else 0.0


def school_best(scan: dict | None) -> dict | None:
    """학교 와이파이 중 가장 센 공유기"""
    best = None
    for b in (scan or {}).get("bss") or []:
        if b.get("ssid") in SCHOOL_SSIDS and (best is None or int(b.get("quality") or 0) > best["quality"]):
            best = {"bssid": str(b.get("bssid") or "").lower(), "quality": int(b.get("quality") or 0)}
    return best


def make_record(place: str, scan: dict, current: dict | None, measure: dict | None, when: datetime | None = None) -> dict:
    when = when or datetime.now()
    sb = school_best(scan)
    near = nearby(scan, (current or {}).get("bssid"))
    me = next((a for a in near if a["current"]), {})
    return {"place": place.strip()[:40], "created_at": when.isoformat(timespec="seconds"),
            "ssid": (current or {}).get("ssid"), "bssid": str((current or {}).get("bssid") or "").lower(),
            "quality": (current or {}).get("quality"), "down_mbps": (measure or {}).get("down_mbps"),
            "gw_ms": ((measure or {}).get("idle_gw") or {}).get("median_ms"),
            "school_quality": sb["quality"] if sb else None, "aps": len(fingerprint(scan)),
            "band": me.get("band"), "channel": me.get("channel"), "ap_name": me.get("name"),
            "aps_info": aps_info(keepable(near)), "fingerprint": fingerprint(scan)}


def keepable(near: list[dict]) -> list[dict]:
    """기록에 이름을 남겨도 되는 공유기: 학교 와이파이와 이 PC에 저장된 와이파이 (주변 개인 핫스팟 이름은 남기지 않음)"""
    return [a for a in near if a["current"] or a.get("connectable") or a.get("ssid") in SCHOOL_SSIDS]


def locate(scan: dict, records: list[dict]) -> dict:
    """지금 위치 추정: 장소별로 가장 닮은 기록의 유사도. 반환 {place, sim, known, ranking}"""
    fp = fingerprint(scan)
    by: dict[str, float] = {}
    for r in records:
        s = similarity(fp, r.get("fingerprint") or {})
        by[r["place"]] = max(by.get(r["place"], 0.0), s)
    ranking = sorted(by.items(), key=lambda x: -x[1])
    if not ranking or ranking[0][1] < KNOWN_SIM:
        return {"place": None, "sim": ranking[0][1] if ranking else 0.0, "known": False,
                "ranking": [{"place": p, "sim": s} for p, s in ranking[:5]]}
    return {"place": ranking[0][0], "sim": ranking[0][1], "known": True,
            "ranking": [{"place": p, "sim": s} for p, s in ranking[:5]]}


def _period(iso: str) -> str:
    try:
        h = datetime.fromisoformat(iso).hour
    except (TypeError, ValueError):
        return "?"
    return "아침" if h < 11 else "점심" if h < 14 else "오후" if h < 18 else "저녁"


def ap_groups(records: list[dict], names: dict[str, str] | None = None) -> list[dict]:
    """모은 기록 보기: 장소마다 연결했던 공유기(BSSID)를 한 줄씩 (같은 장소·같은 BSSID 기록은 합침)
    신호는 평균, 속도는 잰 기록의 중앙값. 장소는 최근에 기록한 곳부터, 장소 안에서는 빠른 공유기부터.
    반환 [{place, last_at, aps: [{bssid, ssid, label, quality, down_mbps, n, n_speed, last_at, ids}]}]"""
    from . import apinfo
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in records:
        groups.setdefault((r.get("place") or "", str(r.get("bssid") or "").lower()), []).append(r)
    places: dict[str, dict] = {}
    for (place, bssid), rs in groups.items():
        rs = sorted(rs, key=lambda x: (x.get("created_at") or "", x.get("id") or 0))
        qs = [int(x["quality"]) for x in rs if x.get("quality") is not None]
        downs = [float(x["down_mbps"]) for x in rs if x.get("down_mbps") is not None]
        last = rs[-1]
        ann = ((last.get("aps_info") or {}).get(bssid) or {}).get("name")
        ap = {"bssid": bssid, "ssid": last.get("ssid"), "label": apinfo.name_of(bssid, names or {}, ann) if bssid else None,
              "quality": round(sum(qs) / len(qs)) if qs else None,
              "down_mbps": round(statistics.median(downs), 1) if downs else None,
              "n": len(rs), "n_speed": len(downs), "last_at": last.get("created_at"),
              "ids": [x.get("id") for x in rs if x.get("id") is not None]}
        g = places.setdefault(place, {"place": place, "last_at": "", "aps": []})
        g["aps"].append(ap)
        g["last_at"] = max(g["last_at"], ap["last_at"] or "")
    out = sorted(places.values(), key=lambda g: g["last_at"], reverse=True)
    for g in out:
        g["aps"].sort(key=lambda a: (a["down_mbps"] is None, -(a["down_mbps"] or 0), -(a["quality"] or 0)))
    return out


def place_stats(records: list[dict], scan: dict | None = None) -> list[dict]:
    """장소별 요약: 기록 수, 속도 중앙값, 학교 와이파이 신호, 지금 위치와 얼마나 가까운지(공유기가 겹치는 정도)"""
    fp = fingerprint(scan) if scan else {}
    groups: dict[str, list[dict]] = {}
    for r in records:
        groups.setdefault(r["place"], []).append(r)
    out = []
    for place, rs in groups.items():
        downs = [r["down_mbps"] for r in rs if r.get("down_mbps")]
        qs = [r["school_quality"] for r in rs if r.get("school_quality") is not None]
        out.append({"place": place, "n": len(rs),
                    "down_mbps": round(statistics.median(downs), 1) if downs else None,
                    "down_min": min(downs) if downs else None, "down_max": max(downs) if downs else None,
                    "school_quality": round(statistics.median(qs)) if qs else None,
                    "periods": sorted({_period(r.get("created_at", "")) for r in rs}),
                    "last": max(r.get("created_at", "") for r in rs),
                    "near": max((similarity(fp, r.get("fingerprint") or {}) for r in rs), default=0.0) if fp else None})
    return sorted(out, key=lambda s: -(s["down_mbps"] or 0))


def rule_pick(here: str | None, stats: list[dict]) -> dict:
    """AI가 없을 때: 지금보다 30% 넘게 빠른 곳 중 가까운(공유기가 겹치는) 곳, 없으면 가장 빠른 곳"""
    cur = next((s for s in stats if s["place"] == here), None)
    base = (cur or {}).get("down_mbps") or 0
    better = [s for s in stats if s["place"] != here and (s["down_mbps"] or 0) > base * 1.3 and s["down_mbps"]]
    if not better:
        return {"go": here, "why": "기록된 곳 중 지금 자리가 가장 빠르거나 비슷해요." if here else "기록이 더 필요해요.",
                "source": "rule"}
    near = [s for s in better if (s.get("near") or 0) >= NEAR_SIM]
    pick = max(near or better, key=lambda s: s["down_mbps"])
    return {"go": pick["place"], "why": f"{pick['place']}은(는) 평균 {pick['down_mbps']:g}Mbps"
                                        + (f"로 지금 자리({base:g}Mbps)보다 빨라요." if base else "로 기록 중 가장 빨라요."),
            "source": "rule"}


CAMPUS_SYSTEM = (
    "너는 안양대학교 캠퍼스 와이파이 안내원이다. 학생이 직접 돌아다니며 기록한 장소별 와이파이 측정값과, 지금 위치 추정을 받는다. "
    "지금 위치에서 와이파이가 더 잘 되는 곳을 하나 고른다. 반드시 [장소별 기록]에 있는 이름만 쓴다. "
    "가까움은 '지금과 공유기가 겹치는 정도'(0~1, 클수록 가까움)와 장소 이름(같은 건물·층)으로 판단한다. "
    "멀리 가는 것보다 가까운 곳을 먼저 권하고, 속도 차이가 작으면(30% 이내) 그대로 있으라고 한다. "
    "기록이 1번뿐이거나 시간대가 다르면 그렇다고 알린다. 숫자는 받은 것만 쓴다. "
    "JSON 하나만 출력한다: {\"go\": \"장소 이름\", \"why\": \"한두 문장\", \"tips\": [\"짧은 조언\"...]}"
)


def facts_text(loc: dict, stats: list[dict], now: datetime | None = None) -> str:
    now = now or datetime.now()
    here = loc.get("place") if loc.get("known") else None
    lines = [f"[지금] {now.strftime('%H:%M')} ({_period(now.isoformat())}), 위치 추정: "
             + (f"{here} (닮은 정도 {loc['sim']:.2f})" if here else "기록이 없는 곳")]
    lines.append("[장소별 기록]")
    for s in stats:
        lines.append(f"- {s['place']}: 속도 중앙값 {s['down_mbps']}Mbps (최소 {s['down_min']}, 최대 {s['down_max']}), "
                     f"학교 와이파이 신호 {s['school_quality']}%, 기록 {s['n']}번, 시간대 {'/'.join(s['periods'])}, "
                     f"지금과 공유기 겹침 {s['near']}")
    return "\n".join(lines)


def ai_pick(loc: dict, stats: list[dict], client, now: datetime | None = None) -> dict | None:
    if client is None or not hasattr(client, "chat_custom") or not stats:
        return None
    from ai.netdoc import extract_json
    names = [s["place"] for s in stats]
    schema = {"type": "object", "properties": {"go": {"type": "string", "enum": names}, "why": {"type": "string"},
                                               "tips": {"type": "array", "items": {"type": "string"}}},
              "required": ["go", "why", "tips"]}
    try:
        from ai import usage
        with usage.purpose("campus"):
            resp = client.chat_custom(CAMPUS_SYSTEM, facts_text(loc, stats, now), schema)
        obj = extract_json((resp.get("message") or {}).get("content", ""))
    except Exception:
        return None
    if obj.get("go") not in names:            # 기록에 없는 장소를 지어내면 버림
        return None
    return {"go": obj["go"], "why": str(obj.get("why") or "").strip(),
            "tips": [str(t).strip() for t in obj.get("tips") or [] if str(t).strip()][:3],
            "source": "ai", "model": resp.get("model") or getattr(client, "model", "")}


def recommend(scan: dict, records: list[dict], client=None, emit: Callable[[str, dict], None] | None = None,
              now: datetime | None = None) -> dict:
    emit = emit or (lambda k, v: None)
    loc = locate(scan, records)
    emit("campus_locate", loc)
    stats = place_stats(records, scan)
    here = loc["place"] if loc["known"] else None
    pick = ai_pick(loc, stats, client, now) or rule_pick(here, stats)
    rep = {"locate": loc, "places": stats, "pick": pick, "records": len(records),
           "stay": pick.get("go") == here}
    emit("campus_pick", pick)
    return rep


def to_row(r: dict) -> tuple:
    return (r["place"], r["created_at"], r.get("ssid"), r.get("bssid"), r.get("quality"), r.get("down_mbps"),
            r.get("gw_ms"), r.get("school_quality"), r.get("aps"), json.dumps(r.get("fingerprint") or {}),
            json.dumps(r.get("aps_info") or {}, ensure_ascii=False))
