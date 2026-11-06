"""C02 와이파이: 연결 상태, 신호 세기, 대역·채널, 블루투스.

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


def collect(env, ctx: dict) -> dict:
    a = ctx.get("adapter") or {}
    r = env.cmd("wlan_interfaces")
    return {"netsh": {"rc": r.rc, "text": r.text}, "adapter_name": a.get("name"),
            "adapter_status": a.get("status"), "radios": ctx.get("radios", []), "services": ctx.get("services", [])}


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
    return Finding(ID, NAME, status, summary, evidence=ev, metrics=m)
