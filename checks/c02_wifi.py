"""C02 와이파이: 연결 상태, 신호 세기, 대역·채널, 블루투스, 같은 이름의 더 좋은 공유기(BSSID).

netsh 출력은 Windows 언어에 따라 항목 이름이 달라서(한국어/영어) 별칭으로 읽는다.
"""
from __future__ import annotations

import re

from . import config
from .models import Finding, Status
from .util import as_list

ID, NAME = "C02", "와이파이"

_ALIASES = {
    "name": ["name", "이름"],
    "description": ["description", "설명"],
    "state": ["state", "상태"],
    "ssid": ["ssid"],
    "bssid": ["bssid", "apbssid"],
    "radio": ["radiotype", "무선종류", "라디오종류", "라디오유형", "송수신장치종류"],
    "auth": ["authentication", "인증"],
    "band": ["band", "대역", "밴드"],
    "channel": ["channel", "채널"],
    "rx_mbps": ["receiverate(mbps)", "수신속도(mbps)"],
    "tx_mbps": ["transmitrate(mbps)", "전송속도(mbps)"],
    "signal": ["signal", "신호"],
    "profile": ["profile", "프로필"],
    "rssi": ["rssi"],
}
_KEYMAP = {alias: field for field, aliases in _ALIASES.items() for alias in aliases}
_CONNECTED = {"connected", "연결됨"}


def parse_netsh(text: str) -> list[dict]:
    """'netsh wlan show interfaces' → 인터페이스별 dict 목록."""
    blocks: list[dict] = []
    cur: dict = {}
    for line in text.splitlines():
        if not line.startswith((" ", "\t")) or ":" not in line:
            continue
        key, _, val = line.partition(":")
        k = re.sub(r"\s+", "", key).lower()
        v = val.strip()
        field = _KEYMAP.get(k)
        if field == "name" and "name" in cur:
            blocks.append(cur)
            cur = {}
        if field:
            cur.setdefault(field, v)
        else:  # 모르는 항목 이름이면 값 모양으로 추정
            if re.fullmatch(r"\d{1,3}\s*%", v):
                cur.setdefault("signal", v)
            elif re.search(r"\bGHz\b", v, re.I):
                cur.setdefault("band", v)
            elif v.lower().startswith("802.11"):
                cur.setdefault("radio", v)
    if cur:
        blocks.append(cur)
    for b in blocks:
        b["connected"] = b.get("state", "").strip().lower() in _CONNECTED or bool(b.get("ssid") and b.get("signal"))
        if b.get("signal"):
            b["signal_pct"] = int(re.sub(r"\D", "", b["signal"]) or 0)
        ch = re.sub(r"\D", "", b.get("channel", ""))
        b["channel_num"] = int(ch) if ch else None
        b["band_norm"] = _band(b)
    return blocks


def _band(b: dict) -> str | None:
    s = b.get("band", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*GHz", s, re.I)
    if m:
        return f"{m.group(1)}GHz"
    ch = b.get("channel_num")
    if ch:
        return "2.4GHz" if ch <= 14 else "5GHz"
    return None


# 주변 공유기 목록: 기준 정보가 필요 없고 Add-Type 컴파일에 1~2초 걸려 미리 시작.
# 스캔(Scan=1)은 하지 않는다: 연결 중 스캔은 잠깐 채널을 비워 동시에 도는 ping 검사(C04·C05)를 흔든다.
# 새로 스캔한 목록은 P24가 옮기기 직전에 다시 확인한다.
BSS_ARGS = {"Scan": 0}
PREFETCH = (("bssids", BSS_ARGS),)


def collect(env, ctx: dict) -> dict:
    a = ctx.get("adapter") or {}
    r = env.cmd("wlan_interfaces")
    try:
        bss = env.cmd("bssids", **BSS_ARGS).data or {}
    except Exception as e:  # 공유기 목록은 덤: 실패해도 와이파이 판정은 한다
        bss = {"ok": False, "errors": [f"bss: {e}"]}
    return {"netsh": {"rc": r.rc, "text": r.text}, "adapter_name": a.get("name"),
            "adapter_status": a.get("status"), "radios": ctx.get("radios", []), "services": ctx.get("services", []),
            "bss": bss}


# ---------------------------------------------------------------- 같은 이름의 다른 공유기 (P24)
def band_of(freq_khz) -> str | None:
    f = (freq_khz or 0) / 1000
    if not f:
        return None
    return "2.4GHz" if f < 3000 else "5GHz" if f < 5925 else "6GHz"


def channel_of(freq_khz) -> int | None:
    f = int((freq_khz or 0) / 1000)
    if 2412 <= f <= 2472:
        return (f - 2407) // 5
    if f == 2484:
        return 14
    if 5000 < f < 5925:
        return (f - 5000) // 5
    if 5925 <= f <= 7125:
        return (f - 5950) // 5
    return None


def bss_score(quality: int, band: str | None) -> int:
    """신호(%) + 5·6GHz 가산점. 약한 5GHz는 2.4GHz보다 못하므로 신호 50% 이상일 때만 더한다."""
    return quality + (config.BSS_BAND_BONUS if band in ("5GHz", "6GHz") and quality >= 50 else 0)


def _mac(m: str) -> list[int] | None:
    try:
        b = [int(x, 16) for x in m.replace("-", ":").split(":")]
    except ValueError:
        return None
    return b if len(b) == 6 else None


def same_router(a: str, b: str) -> bool:
    """공유기 한 대가 대역마다 내보내는 주소인가: 앞 4바이트가 같고(첫 바이트의 '임의 주소' 비트는 무시)
    끝 2바이트 차이가 작다. 실제 집 공유기: 28:4e:e9:29:1d:0c(5G) / 28:4e:e9:29:1d:0d(2.4G)"""
    x, y = _mac(a or ""), _mac(b or "")
    if not x or not y or x == y:
        return False
    if (x[0] & ~0x02) != (y[0] & ~0x02) or x[1:4] != y[1:4]:
        return False
    return abs(((x[4] << 8) | x[5]) - ((y[4] << 8) | y[5])) <= config.PEER_MAC_GAP


def band_peer(bss_raw: dict | None, ssid: str | None, cur_bssid: str | None, cur_quality: int | None,
              cur_band: str | None) -> dict | None:
    """지금 2.4GHz인데, 같은 공유기가 다른 이름으로 내보내는 5·6GHz 와이파이가 저장돼 있고 신호도 충분한가 (P25)"""
    if cur_band != "2.4GHz" or not bss_raw or not bss_raw.get("ok"):
        return None
    cur = bss_raw.get("current") or {}
    ssid = cur.get("ssid") or ssid
    cur_bssid = (cur.get("bssid") or cur_bssid or "").lower()
    q_now = cur_quality if cur_quality is not None else cur.get("quality")
    saved = {str(p) for p in as_list(bss_raw.get("profiles"))}
    best = None
    for b in as_list(bss_raw.get("bss")):
        name, mac = b.get("ssid"), str(b.get("bssid") or "").lower()
        band = band_of(b.get("freq_khz"))
        q = int(b.get("quality") or 0)
        if not name or name == ssid or band not in ("5GHz", "6GHz") or b.get("type", 1) != 1:
            continue
        if name not in saved or not same_router(cur_bssid, mac):
            continue
        if q < config.PEER_MIN_QUALITY or (q_now is not None and q < int(q_now) - config.PEER_MAX_DROP):
            continue
        if best is None or q > best["quality"]:
            best = {"ssid": name, "profile": name, "bssid": mac, "quality": q, "band": band,
                    "channel": channel_of(b.get("freq_khz"))}
    return best


_BLOCK5 = (36, 52, 100, 116, 132, 149, 165)     # 5GHz 80MHz 묶음의 첫 채널


def _chan_group(band: str | None, ch: int | None):
    """같이 쓰는(겹치는) 채널끼리 같은 값. 2.4GHz는 채널 번호 자체(겹침은 따로 ±4로 봄)"""
    if ch is None:
        return None
    if band == "5GHz":
        starts = [s for s in _BLOCK5 if s <= ch]
        return ("5", starts[-1]) if starts else ("5", ch)
    if band == "6GHz":
        return ("6", (ch - 1) // 16)
    return ("2.4", ch)


def _overlaps(band: str | None, a: int | None, b: int | None) -> bool:
    if a is None or b is None:
        return False
    if band == "2.4GHz":
        return abs(a - b) <= 4               # 20MHz 폭, 채널 간격 5MHz → 1·6·11만 서로 안 겹침
    return _chan_group(band, a) == _chan_group(band, b)


def same_radio(a: str, b: str) -> bool:
    """같은 공유기 안테나가 이름(SSID)만 여러 개로 내보내는 주소인가: 같은 채널에서 여섯 바이트 중 하나만 다름.
    실제: 학교 ANYANG_UNIV 44:1e:98:48:c4:fc / AYU_Guest 44:1e:98:08:c4:fc, KT 16:e6:6b:01:99:cc / 1a:e6:6b:01:99:cc"""
    x, y = _mac(a or ""), _mac(b or "")
    if not x or not y:
        return False
    return sum(1 for i in range(6) if x[i] != y[i]) <= 1


def channel_crowd(bss_raw: dict | None, cur_bssid: str | None, cur_band: str | None, cur_channel: int | None) -> dict | None:
    """지금 채널을 같이 쓰는 다른 공유기 (주변 공유기 목록에서 셈, 검사 시간 늘지 않음).
    공유기 한 대가 이름 여러 개로 내보내는 것(KT_WiFi_7_99C6 / KT_WiFi_99C6)은 한 대로 센다.
    붐비면 같은 대역에서 덜 붐비는 채널도 알려 준다 (내 공유기라면 관리 화면에서 바꿀 수 있음)."""
    if not bss_raw or not bss_raw.get("ok") or cur_band not in ("2.4GHz", "5GHz", "6GHz"):
        return None
    if not bss_raw.get("scanned") and len(as_list(bss_raw.get("bss"))) < config.CROWD_MIN_SEEN:
        return None                           # Windows가 기억해 둔 목록이 너무 짧으면 '한산'이라고 말할 수 없음
    cur_bssid = str(cur_bssid or (bss_raw.get("current") or {}).get("bssid") or "").lower()
    routers: list[dict] = []                  # 같은 공유기끼리 묶음
    for b in sorted(as_list(bss_raw.get("bss")), key=lambda x: -int(x.get("quality") or 0)):
        k = str(b.get("bssid") or "").lower()
        band = band_of(b.get("freq_khz"))
        if not k or band != cur_band or b.get("type", 1) != 1:
            continue
        ch = channel_of(b.get("freq_khz"))
        if k == cur_bssid or same_router(k, cur_bssid) or (ch == cur_channel and same_radio(k, cur_bssid)):
            if cur_channel is None:
                cur_channel = ch
            continue
        r = next((x for x in routers if x["ch"] == ch and (same_router(k, x["bssid"]) or same_radio(k, x["bssid"]))), None)
        if r is None:
            routers.append({"bssid": k, "ssid": b.get("ssid") or "(이름 숨김)", "ch": ch, "q": int(b.get("quality") or 0)})
    if cur_channel is None:
        return None
    near = [r for r in routers if _overlaps(cur_band, cur_channel, r["ch"])]
    strong = [r for r in near if r["q"] >= config.CROWD_MIN_QUALITY]
    level = "busy" if len(strong) >= config.CROWD_BUSY else "some" if strong else "clear"
    out = {"band": cur_band, "channel": cur_channel, "strong": len(strong), "weak": len(near) - len(strong),
           "names": [r["ssid"] for r in strong[:3]], "level": level, "seen": len(routers), "best": None}
    if level == "busy":
        cands = (1, 6, 11) if cur_band == "2.4GHz" else (36, 149) if cur_band == "5GHz" else ()
        scored = [(sum(1 for r in routers if r["q"] >= config.CROWD_MIN_QUALITY and _overlaps(cur_band, c, r["ch"])), c)
                  for c in cands if not _overlaps(cur_band, c, cur_channel)]
        if scored:
            n, c = min(scored)
            if len(strong) - n >= config.CROWD_BETTER_BY:
                out["best"] = {"channel": c, "strong": n}
    return out


def crowd_text(cc: dict | None) -> str:
    if not cc or cc["level"] == "clear":
        return ""
    names = ", ".join(cc["names"])
    t = f"지금 채널({cc['band']} {cc['channel']})을 주변 공유기 {cc['strong']}대가 같이 써요" + (f" ({names} 등)" if names else "")
    if cc.get("best"):
        t += (f". 내 공유기라면 관리 화면에서 채널을 {cc['best']['channel']}번으로 바꾸면 덜 붐벼요"
              f" (그 채널은 {cc['best']['strong']}대)")
    return t


def analyze_bss(bss_raw: dict | None, ssid: str | None, cur_bssid: str | None, cur_quality: int | None,
                cur_band: str | None) -> dict:
    """같은 SSID의 공유기 중 지금보다 확실히 나은 것이 있으면 better_bss로 돌려준다."""
    if not bss_raw:
        return {}
    if not bss_raw.get("ok"):
        e = "; ".join(map(str, as_list(bss_raw.get("errors"))))[:200]
        # Windows 11 24H2: 위치 권한이 꺼져 있으면 공유기 목록 API가 '액세스 거부(5)'
        return {"bss_error": e, "bss_location": bool(re.search(r"\(5\)|access is denied|액세스가 거부", e, re.I))}
    cur = bss_raw.get("current") or {}
    ssid = cur.get("ssid") or ssid
    cur_bssid = (cur.get("bssid") or cur_bssid or "").lower()
    if not ssid:
        return {}
    seen: dict[str, dict] = {}
    for b in as_list(bss_raw.get("bss")):
        k = str(b.get("bssid") or "").lower()
        if b.get("ssid") != ssid or b.get("type", 1) != 1 or not k:
            continue
        e = {"bssid": k, "quality": int(b.get("quality") or 0), "rssi": b.get("rssi"),
             "band": band_of(b.get("freq_khz")), "channel": channel_of(b.get("freq_khz"))}
        if k not in seen or e["quality"] > seen[k]["quality"]:
            seen[k] = e
    same = sorted(seen.values(), key=lambda e: -bss_score(e["quality"], e["band"]))
    me = seen.get(cur_bssid) or {}
    q_now = cur_quality if cur_quality is not None else (cur.get("quality") if cur else me.get("quality"))
    band_now = cur_band or me.get("band")
    out = {"bss_same": len(same), "bss_list": same[:5]}
    others = [e for e in same if e["bssid"] != cur_bssid]
    if q_now is None or not others:
        return out
    best = others[0]
    gain = bss_score(best["quality"], best["band"]) - bss_score(int(q_now), band_now)
    if best["quality"] >= config.BSS_MIN_QUALITY and gain >= config.BSS_MIN_GAIN:
        out["better_bss"] = best | {"gain": gain}
    return out


def _radio_state(radios, kind: str) -> str | None:
    for r in as_list(radios):
        if str(r.get("kind", "")).lower() == kind.lower():
            return str(r.get("state", ""))
    return None


def judge(raw: dict) -> Finding:
    text = (raw.get("netsh") or {}).get("text", "") or ""
    wifi_radio = _radio_state(raw.get("radios"), "WiFi")
    bt_radio = _radio_state(raw.get("radios"), "Bluetooth")
    bt_on = (bt_radio or "").lower() == "on"
    base = {"wifi_radio": wifi_radio, "bluetooth": bt_radio}

    svc = {str(x.get("name", "")).lower(): x for x in as_list(raw.get("services"))}
    wl = svc.get("wlansvc")
    if wl and str(wl.get("status")).lower() != "running":
        return Finding(ID, NAME, Status.PROBLEM, f"미연결, WLAN 자동 구성 서비스 꺼짐 ({wl.get('start')})",
                       evidence=f"WlanSvc 상태 {wl.get('status')}, 시작 유형 {wl.get('start')}",
                       metrics=base | {"connected": False, "wlansvc_stopped": True})
    if wifi_radio and wifi_radio.lower() == "disabled":
        return Finding(ID, NAME, Status.PROBLEM, "미연결, 무선 하드웨어 스위치 꺼짐",
                       evidence="노트북의 무선 스위치(Fn 키 등)가 꺼져 있음", metrics=base | {"connected": False, "radio_hw_off": True})
    if wifi_radio and wifi_radio.lower() == "off":
        return Finding(ID, NAME, Status.PROBLEM, "미연결, 와이파이 꺼짐 (비행기 모드 또는 무선 끔)",
                       evidence=f"무선 스위치 상태: Wi-Fi {wifi_radio}", metrics=base | {"connected": False, "radio_off": True})
    if "wlansvc" in text.lower():
        return Finding(ID, NAME, Status.PROBLEM, "미연결, WLAN 자동 구성 서비스 꺼짐",
                       evidence=text.strip()[:300], metrics=base | {"connected": False, "wlansvc_stopped": True})
    if re.search(r"no wireless interface|무선 인터페이스가 없", text, re.I):
        return Finding(ID, NAME, Status.PROBLEM, "미연결, 무선 인터페이스 없음",
                       evidence=text.strip()[:300], metrics=base | {"connected": False})

    blocks = parse_netsh(text)
    name = raw.get("adapter_name")
    iface = next((b for b in blocks if name and b.get("name") == name), blocks[0] if blocks else None)

    # Windows 11 24H2부터 netsh wlan은 '위치' 권한이 꺼져 있으면 정보를 주지 않는다
    if (iface is None or "signal_pct" not in iface) and re.search(r"location|위치", text, re.I):
        if (raw.get("adapter_status") or "").lower() == "up":
            return Finding(ID, NAME, Status.NORMAL, "연결됨 (신호 확인 불가: Windows 위치 권한 필요)",
                           evidence="설정 > 개인 정보 및 보안 > 위치 를 켜면 신호·대역을 읽을 수 있음",
                           metrics=base | {"connected": True, "limited": True})
        return Finding(ID, NAME, Status.PROBLEM, "미연결", evidence="어댑터 상태가 Up 아님 (위치 권한이 없어 상세 정보 없음)",
                       metrics=base | {"connected": False, "limited": True})

    if iface is None:
        return Finding(ID, NAME, Status.PROBLEM, "미연결", evidence=text.strip()[:300] or "netsh 출력 없음",
                       metrics=base | {"connected": False})

    m = base | {
        "connected": iface["connected"], "ssid": iface.get("ssid"), "profile": iface.get("profile"),
        "bssid": iface.get("bssid"),
        "signal": iface.get("signal_pct"), "rssi": iface.get("rssi"),
        "band": iface.get("band_norm"), "channel": iface.get("channel_num"), "radio": iface.get("radio"),
        "rx_mbps": iface.get("rx_mbps"), "tx_mbps": iface.get("tx_mbps"), "state": iface.get("state"),
    }
    m |= analyze_bss(raw.get("bss"), iface.get("ssid"), iface.get("bssid"), iface.get("signal_pct"),
                     iface.get("band_norm"))
    peer = band_peer(raw.get("bss"), iface.get("ssid"), iface.get("bssid"), iface.get("signal_pct"),
                     iface.get("band_norm"))
    if peer:
        m["band_peer"] = peer
    cc = channel_crowd(raw.get("bss"), iface.get("bssid"), iface.get("band_norm"), iface.get("channel_num"))
    if cc:
        m["channel_crowd"] = cc
    if not iface["connected"]:
        return Finding(ID, NAME, Status.PROBLEM, f"미연결 ({iface.get('state', '상태 모름')})",
                       evidence=f"인터페이스 {iface.get('name')} 상태: {iface.get('state')}", metrics=m)

    sig = iface.get("signal_pct")
    parts = ["연결됨"]
    if sig is not None:
        parts.append(f"신호 {sig}%")
    band = iface.get("band_norm")
    if band:
        parts.append(f"{band} 채널 {iface['channel_num']}" if band == "2.4GHz" and iface.get("channel_num") else band)
    if bt_on:
        parts.append("블루투스 켜짐")
    summary = ", ".join(parts)
    ev = (f"SSID {iface.get('ssid')}, {iface.get('radio')}, 채널 {iface.get('channel')}, "
          f"수신 {iface.get('rx_mbps')}Mbps / 전송 {iface.get('tx_mbps')}Mbps")

    if sig is None or sig >= config.SIGNAL_NORMAL_MIN:
        status = Status.NORMAL
    elif sig >= config.SIGNAL_WARN_MIN:
        status = Status.WARNING
    else:
        status = Status.PROBLEM
        summary += " (약함)"
    better = m.get("better_bss")
    if m.get("bss_same"):
        ev += f". 같은 이름 공유기 {m['bss_same']}개"
    if better:
        ev += f", 더 좋은 공유기 {better['bssid']} (신호 {better['quality']}%, {better['band']} 채널 {better['channel']})"
        summary += f", 같은 이름의 더 좋은 공유기 있음 (신호 {better['quality']}%, {better['band']})"
    if cc and cc["level"] != "clear":
        ev += f". {crowd_text(cc)}"
        if cc["level"] == "busy":
            summary += f", 채널 붐빔 (주변 공유기 {cc['strong']}대)"
    if peer:
        ev += f". 같은 공유기의 {peer['band']} 와이파이 '{peer['ssid']}' 저장돼 있음 (신호 {peer['quality']}%)"
        summary += f", 같은 공유기의 {peer['band']} 와이파이 있음 (신호 {peer['quality']}%)"
    return Finding(ID, NAME, status, summary, evidence=ev, metrics=m)
