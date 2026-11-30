"""주변 공유기 목록 읽기 (bssid.ps1·스캔 결과 → 공유기 하나씩, 연결할 수 있는 것 표시). assist/net.py가 씀.
(예전 캠퍼스 와이파이 지도 기능은 11/30에 지움: 강의실별 학습(밴딧)과 공유기 데이터 모으기가 대신함)
"""
from __future__ import annotations


def nearby(scan: dict | None, current_bssid: str | None = None, limit: int = 15) -> list[dict]:
    """주변 공유기 목록 (지금 공유기 먼저, 나머지는 센 순서, 같은 주소는 한 번)
    [{bssid, ssid, quality, band, channel, name, label, current}]
    name·label: 공유기가 스스로 알린 이름 (없으면 None)"""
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
                       "label": ann, "current": k == cur,
                       "connectable": bool(b.get("ssid")) and b.get("ssid") in saved}
    out = sorted(seen.values(), key=lambda x: (not x["current"], -x["quality"]))
    return out[:limit] if limit else out
