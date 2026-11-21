"""공유기를 알아보기 쉽게: MAC 주소(BSSID) 대신 쓸 이름

모든 공유기가 꼭 알리는 고유 번호는 BSSID 하나뿐이다. 그래서 고유 키는 그대로 BSSID로 두고, 사람이 읽을 이름을 붙인다.
1. 공유기가 스스로 알리는 이름 (스캔 때 받은 정보 요소, bssid.ps1 Ies=1)
   - Cisco: 요소 133 (Aironet), 10번째 바이트부터 16바이트가 AP 이름 (예: ARI-3F-AP02)
   - Aruba: 제조사 요소 00:0B:86, 하위 종류 3 = AP 이름
   - 집 공유기: WPS 요소 00:50:F2 종류 4의 Device Name / 제조사·모델 (예: ipTIME A2004MU)
2. 이름을 알리지 않으면, 처음 기록한 장소로 별명: '도서관 3층 공유기', 같은 곳에 둘째면 '도서관 3층 공유기 2'
   같은 공유기 안테나가 와이파이 이름(SSID)·주파수마다 주소를 따로 쓰므로, 앞 다섯 바이트가 같으면 한 공유기로 본다.
"""
from __future__ import annotations

import base64
import string

PRINTABLE = set(string.printable) - set("\t\n\r\x0b\x0c")
OUI_ARUBA = b"\x00\x0b\x86"
OUI_WPS = b"\x00\x50\xf2"


def _text(b: bytes) -> str:
    s = b.split(b"\x00", 1)[0].decode("utf-8", "replace")
    s = "".join(ch for ch in s if ch in PRINTABLE or ord(ch) > 127).strip()
    return s[:32]


def _wps(data: bytes) -> dict:
    """WPS 속성 (2바이트 종류, 2바이트 길이, 빅 엔디언)"""
    out, i = {}, 0
    while i + 4 <= len(data):
        t, n = int.from_bytes(data[i:i + 2], "big"), int.from_bytes(data[i + 2:i + 4], "big")
        v = data[i + 4:i + 4 + n]
        if t == 0x1011:
            out["device"] = _text(v)
        elif t == 0x1021:
            out["maker"] = _text(v)
        elif t == 0x1023:
            out["model"] = _text(v)
        i += 4 + n
    return out


def parse_ies(raw: str | bytes | None) -> dict:
    """정보 요소에서 공유기 이름 찾기. 반환 {name, source} (못 찾으면 name None)"""
    if not raw:
        return {"name": None, "source": None}
    try:
        b = base64.b64decode(raw) if isinstance(raw, str) else bytes(raw)
    except (ValueError, TypeError):
        return {"name": None, "source": None}
    found: dict[str, str] = {}
    i = 0
    while i + 2 <= len(b):
        eid, n = b[i], b[i + 1]
        data = b[i + 2:i + 2 + n]
        if len(data) < n:
            break
        if eid == 133 and n >= 26:                                   # Cisco Aironet
            name = _text(data[10:26])
            if name:
                found.setdefault("cisco", name)
        elif eid == 221 and n >= 5:
            oui = data[:3]
            if oui == OUI_ARUBA and data[3] == 3:                     # Aruba AP 이름
                name = _text(data[5:])
                if name:
                    found.setdefault("aruba", name)
            elif oui == OUI_WPS and data[3] == 4:                     # WPS
                w = _wps(data[4:])
                name = w.get("device") or " ".join(x for x in (w.get("maker"), w.get("model")) if x)
                if name:
                    found.setdefault("wps", name)
        i += 2 + n
    for src in ("cisco", "aruba", "wps"):
        if src in found:
            return {"name": found[src], "source": src}
    return {"name": None, "source": None}


def group_key(bssid: str | None) -> str:
    """같은 공유기(안테나)로 볼 키: 앞 다섯 바이트"""
    parts = str(bssid or "").lower().replace("-", ":").split(":")
    return ":".join(parts[:5]) if len(parts) == 6 else str(bssid or "").lower()


def short(bssid: str | None) -> str:
    """끝 두 바이트만 (같은 이름이 둘일 때 구분용)"""
    parts = str(bssid or "").upper().split(":")
    return ":".join(parts[-2:]) if len(parts) == 6 else str(bssid or "")


def labels(records: list[dict]) -> dict[str, str]:
    """기록(시간 순)에서 공유기 별명 {group_key: 별명}. 공유기가 알린 이름이 있으면 그것을 씀"""
    out: dict[str, str] = {}
    per_place: dict[str, int] = {}
    for r in sorted(records, key=lambda x: (x.get("created_at") or "", x.get("id") or 0)):
        info = r.get("aps_info") or {}
        for b, a in info.items():                                    # 공유기가 알린 이름은 어디서 봤든 그대로
            if a.get("name") and group_key(b) not in out:
                out[group_key(b)] = a["name"]
        cur = r.get("bssid")
        if not cur or group_key(cur) in out:
            continue
        place = r.get("place") or "이름 없는 장소"
        per_place[place] = per_place.get(place, 0) + 1
        k = per_place[place]
        out[group_key(cur)] = f"{place} 공유기" + (f" {k}" if k > 1 else "")
    return out


def name_of(bssid: str | None, names: dict[str, str], announced: str | None = None) -> str | None:
    if announced:
        return announced
    return names.get(group_key(bssid)) if bssid else None
