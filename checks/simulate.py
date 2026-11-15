"""시뮬레이션 원자료: 고장 F01~F10(+추가 상황)을 실제 명령 출력과 같은 모양으로 만든다.

쓰임: 화면·AI 진단 개발, 판정 코드 테스트. 실제 검증 실험(40회)은 진짜 고장으로 한다.
수치는 개발 노트북에서 실제로 볼 법한 값으로 정했다 (대회 규칙: 직접 만든 시뮬레이션 데이터).

python -m checks --sim F01
"""
from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone

from . import config
from .c03_ip import dns_mode, dns_source

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 11, 5, 11, 0, 0, tzinfo=KST)


def _t(dt: datetime) -> str:
    return dt.isoformat(timespec="microseconds")


# ------------------------------------------------------------------ 조각 만들기
def netsh_ko(connected=True, ssid="AY_WiFi", signal=88, band="5 GHz", channel=149, radio="802.11ax",
             rx=1201, tx=1201, bssid="70:5d:cc:aa:bb:cc") -> str:
    head = ("\r\n시스템에 1 인터페이스가 있습니다.\r\n\r\n"
            "    이름                   : Wi-Fi\r\n"
            "    설명                   : Intel(R) Wi-Fi 6E AX211 160MHz\r\n"
            "    GUID                   : 5a1c2e7b-0c3d-4f1e-9a52-3b7c8d9e0f11\r\n"
            "    물리적 주소            : 8c:b8:7e:12:34:56\r\n"
            "    인터페이스 유형        : 기본\r\n")
    if not connected:
        return head + ("    상태                   : 연결 끊김\r\n"
                       "    무선 상태              : 하드웨어 켜짐, 소프트웨어 켜짐\r\n\r\n"
                       "    호스트된 네트워크 상태 : 사용할 수 없음\r\n")
    return head + (
        "    상태                   : 연결됨\r\n"
        f"    SSID                   : {ssid}\r\n"
        f"    AP BSSID               : {bssid}\r\n"
        "    대역                   : " + band + "\r\n"
        "    채널                   : " + str(channel) + "\r\n"
        "    연결 상태              : 연결됨\r\n"
        "    네트워크 유형          : 인프라\r\n"
        f"    무선 종류              : {radio}\r\n"
        "    인증                   : WPA2-개인\r\n"
        "    암호                   : CCMP\r\n"
        "    연결 모드              : 자동 연결\r\n"
        f"    수신 속도(Mbps)        : {rx}\r\n"
        f"    전송 속도(Mbps)        : {tx}\r\n"
        f"    신호                   : {signal}%\r\n"
        f"    프로필                 : {ssid}\r\n"
        "    QoS MSCS 구성됨        : 0\r\n\r\n"
        "    호스트된 네트워크 상태 : 사용할 수 없음\r\n")


def bss_entry(bssid, quality, freq_mhz, ssid="AY_WiFi") -> dict:
    """bssid.ps1 한 줄 (WLAN API 값 그대로: 신호 %, 중심 주파수 kHz)"""
    return {"ssid": ssid, "bssid": bssid, "rssi": quality // 2 - 100, "quality": quality, "freq_khz": freq_mhz * 1000,
            "phy": 10, "type": 1}


def bss_state(current: dict | None, entries: list[dict], profiles: list[str] | None = None) -> dict:
    return {"ok": True, "scanned": False, "iface": {"guid": "5a1c2e7b-0c3d-4f1e-9a52-3b7c8d9e0f11",
                                                    "desc": "Intel(R) Wi-Fi 6E AX211 160MHz", "state": 1},
            "current": current, "bss": entries, "profiles": profiles if profiles is not None else ["AY_WiFi"],
            "errors": [], "ms": 1400}


def ping(target, sent=50, lost=0, avg=4, jitter=2) -> dict:
    if lost >= sent or sent == 0:
        n = min(sent, config.PING_EARLY_STOP) if sent else config.PING_EARLY_STOP
        return {"target": target, "sent": n, "received": 0, "rtts": [], "statuses": {"TimedOut": n},
                "stopped_early": True, "error": ""}
    recv = sent - lost
    rtts = [max(1, avg + ((i * 7) % (2 * jitter + 1)) - jitter) for i in range(recv)]
    return {"target": target, "sent": sent, "received": recv, "rtts": rtts,
            "statuses": {"TimedOut": lost} if lost else {}, "stopped_early": False, "error": ""}


def dns_results(servers, ok=True, ms=24, error="") -> list[dict]:
    out = []
    for n in config.DNS_NAMES:
        for s in servers:
            out.append({"name": n, "server": s, "ok": ok, "ms": ms if ok else (ms or 2000),
                        "answers": ["223.130.200.104"] if ok else [], "error": "" if ok else error})
    return out


def web_result(url, ok=True, code=200, ms=180, status="", error="", via_proxy=False, proxy="", tcp_direct=True):
    host = url.split("/")[2]
    return {"url": url, "host": host, "ok": ok, "code": code if ok else 0, "ms": ms, "status": status,
            "error": error, "via_proxy": via_proxy, "proxy": proxy, "tcp_direct": tcp_direct}


def wlan_event(dt, eid, ssid="AY_WiFi", reason="", code=""):
    return {"t": _t(dt), "id": eid, "ssid": ssid, "profile": ssid, "reason": reason, "code": code, "mode": "자동 연결"}


def base_state() -> dict:
    d2 = NOW - timedelta(days=2)
    d1 = NOW - timedelta(days=1)
    wlan = [
        wlan_event(d2.replace(hour=10, minute=0), 8001),
        wlan_event(d2.replace(hour=13, minute=20), 8003, reason="사용자가 연결을 끊었습니다.", code="0x40000"),
        wlan_event(d2.replace(hour=13, minute=25), 8001),
        wlan_event(d1.replace(hour=0, minute=10, second=2), 8003, reason="시스템이 절전 모드로 전환됩니다."),
        wlan_event(d1.replace(hour=8, minute=30, second=15), 8001),
        wlan_event(d1.replace(hour=15, minute=2), 8003, reason="드라이버가 연결을 끊었습니다.", code="0x50002"),
        wlan_event(d1.replace(hour=15, minute=2, second=20), 8001),
    ]
    power = [
        {"t": _t(d1.replace(hour=0, minute=10, second=10)), "kind": "sleep", "id": 506},
        {"t": _t(d1.replace(hour=8, minute=30, second=0)), "kind": "resume", "id": 507},
    ]
    return {
        "adapter": {
            "name": "Wi-Fi", "desc": "Intel(R) Wi-Fi 6E AX211 160MHz", "index": 12,
            "guid": "{5A1C2E7B-0C3D-4F1E-9A52-3B7C8D9E0F11}", "status": "Up", "admin_status": "Up",
            "media_state": "Connected", "link_speed": "1.2 Gbps", "mac": "8C-B8-7E-12-34-56",
            "driver_version": "23.60.1.2", "driver_date": "2024-06-14", "driver_provider": "Intel",
            "ipv4_binding": True, "ipv6_binding": True,
        },
        "services": [{"name": n, "status": "Running", "start": st} for n, st in
                     (("WlanSvc", "Automatic"), ("Dhcp", "Automatic"), ("Dnscache", "Automatic"), ("NlaSvc", "Automatic"),
                      ("BFE", "Automatic"), ("mpssvc", "Automatic"), ("W32Time", "Manual"))],
        "pnp": [{"name": "Intel(R) Wi-Fi 6E AX211 160MHz", "status": "OK", "problem": 0}],
        "probe": {"status": 200, "body": "Microsoft Connect Test", "location": "", "date": "Thu, 05 Nov 2026 02:00:00 GMT",
                  "skew_sec": 1, "error": ""},
        "dns_control": {"server": "1.1.1.1", "name": "naver.com", "ok": True, "ms": 18, "error": ""},
        "ip": {
            "addresses": [{"address": "192.168.0.23", "prefix": 24, "origin": "Dhcp", "state": "Preferred"}],
            "dhcp": "Enabled", "connection_state": "Connected", "gateways": ["192.168.0.1"], "mtu": 1500,
            "dns_servers": ["192.168.0.1"], "dns_static": "", "dns_dhcp": "192.168.0.1", "dhcp_server": "192.168.0.1",
        },
        "radios": [{"kind": "WiFi", "state": "On", "name": "Wi-Fi"},
                   {"kind": "Bluetooth", "state": "Off", "name": "Bluetooth"}],
        "netsh": netsh_ko(),
        # 공유기 한 대가 2.4GHz·5GHz를 같은 이름으로 내보냄 + 이웃집 와이파이. 지금 5GHz 88%가 가장 좋음
        "bss": bss_state({"ssid": "AY_WiFi", "bssid": "70:5d:cc:aa:bb:cc", "profile": "AY_WiFi", "quality": 88,
                          "phy": 10, "rx_kbps": 1201000, "tx_kbps": 1201000, "state": 1},
                         [bss_entry("70:5d:cc:aa:bb:cc", 88, 5745), bss_entry("70:5d:cc:aa:bb:cb", 92, 2437),
                          bss_entry("88:36:6c:01:02:03", 64, 5180, ssid="KT_GiGA_5G")]),
        "gw_ping": ping("192.168.0.1", avg=4),
        "ext_ping": ping(config.EXTERNAL_TARGET, avg=38, jitter=4),
        "ext_fallback": None,
        "dns": dns_results(["192.168.0.1"], ms=24),
        "web": [web_result(u, ms=210 + 40 * i) for i, u in enumerate(config.WEB_URLS)],
        "settings": {
            "proxy": {"enabled": False, "server": "", "host": "", "port": 0, "reachable": None,
                      "bypass": "", "pac": ""},
            "hosts": {"path": r"C:\Windows\System32\drivers\etc\hosts", "entries": []},
            "firewall": {
                "profiles": [{"name": n, "enabled": "True", "default_outbound": "NotConfigured"}
                             for n in ("Domain", "Private", "Public")],
                "active_categories": ["Private"],
                "outbound_block_rules": [{  # 게임 런처가 만든 흔한 규칙: 판정에 걸리면 안 됨
                    "name": "Block GameLauncher telemetry", "group": "", "profile": "Any",
                    "program": r"C:\Games\Launcher\telemetry.exe", "package": "", "protocol": "Any",
                    "remote_port": "Any", "remote_addr": "Any"}],
            },
            "winhttp": {"enabled": False, "server": "", "reachable": None},
            "env_proxy": [],
            "routes": [{"dest": "0.0.0.0/0", "next_hop": "192.168.0.1", "index": 12, "alias": "Wi-Fi", "metric": 35,
                        "protocol": "NetMgmt", "if_status": "Up"}],
            "nrpt": [],
            "errors": [],
        },
        "wlanlog": {"days": config.LOG_DAYS, "since": _t(NOW - timedelta(days=3)), "wlan": wlan, "power": power,
                    "errors": []},
        "power": {
            "adapter": "Wi-Fi", "allow_turn_off": "Enabled",
            "advanced": [
                {"name": "MIMO Power Save Mode", "value": "Auto SMPS", "keyword": "MIMOPowerSaveMode", "raw": "0"},
                {"name": "Preferred Band", "value": "1. No Preference", "keyword": "RoamingPreferredBandType", "raw": "0"},
                {"name": "Roaming Aggressiveness", "value": "3. Medium", "keyword": "RoamAggressiveness", "raw": "2"},
            ],
            "plan": {"ac": 0, "dc": 2}, "on_ac": True, "errors": [],
        },
    }


SCHOOL_URLS = ["https://www.anyang.ac.kr/", "https://portal.anyang.ac.kr/", "https://sims.anyang.ac.kr/"]


def base_probes() -> dict:
    """AI 정밀 진단 추가 검사의 정상 원자료 (modes/probe.py가 부르는 명령별)"""
    ips = {"www.youtube.com": "142.250.207.14", "www.google.com": "142.250.196.100", "www.naver.com": "223.130.200.236",
           "www.daum.net": "121.53.105.193", "www.kakao.com": "211.249.220.24", "www.microsoft.com": "23.40.100.36",
           "www.cloudflare.com": "104.16.124.96"}
    return {
        "probe_sites": {"sites": [{"host": h, "ips": [ip], "ip": ip, "dns_ok": True, "tcp_ok": True, "ms": 18 + 3 * i,
                                   "error": ""} for i, (h, ip) in enumerate(ips.items())], "ms": 900},
        "probe_path": {"target": config.EXTERNAL_TARGET, "reached": True, "ms": 400, "hops": [
            {"ttl": 1, "addr": "192.168.0.1", "status": "TtlExpired", "ms": 3},
            {"ttl": 2, "addr": "10.40.0.1", "status": "TtlExpired", "ms": 9},
            {"ttl": 3, "addr": "112.188.3.1", "status": "TtlExpired", "ms": 12},
            {"ttl": 4, "addr": config.EXTERNAL_TARGET, "status": "Success", "ms": 37}]},
        "probe_ports": {"ports": [{"target": f"{ip}:{port}", "ip": ip, "port": port, "ok": True, "ms": 20, "error": ""}
                                  for ip in ("1.1.1.1", "8.8.8.8") for port in (53, 443)], "ms": 60},
        # 안양대 모드: 학교 사이트 열기(web)와 주소 찾기를 따로 흉내 냄
        "school_web": {u: web_result(u, ms=260 + 40 * i) for i, u in enumerate(SCHOOL_URLS)},
        "dns_fail": {},           # {DNS 서버: [못 찾는 이름]}
        "probe_mtu": {"target": config.EXTERNAL_TARGET, "largest_ok": 1472,
                      "sizes": [{"size": n, "ok": True, "status": "Success"} for n in (1472, 1452, 1400, 1300, 1200, 1000, 548)]},
    }


def probe_runner(name: str):
    """시뮬레이션 고장에서 추가 검사 명령을 흉내 내는 함수 (cmd, **args) → 원자료"""
    key = name.upper()
    s = copy.deepcopy(base_state())
    s["probes"] = base_probes()
    SCENARIOS[key][1](s)

    def run(cmd: str, **args) -> dict:
        if cmd == "dns":
            bad = s["probes"].get("dns_fail") or {}
            return {"results": [{"name": n, "server": sv, "ok": n not in bad.get(sv, []), "ms": 20 + 5 * i,
                                 "answers": [] if n in bad.get(sv, []) else ["1.2.3.4"],
                                 "error": "이름 없음" if n in bad.get(sv, []) else ""}
                                for i, sv in enumerate(args.get("Servers") or []) for n in args.get("Names") or []]}
        if cmd == "web":
            urls = args.get("Urls") or []
            return {"results": [copy.deepcopy(s["probes"]["school_web"].get(u) or web_result(u)) for u in urls]}
        return copy.deepcopy(s["probes"][cmd])
    return run


def assemble(s: dict) -> tuple[dict, dict]:
    ctx = {"adapter": s["adapter"], "ip": s["ip"], "radios": s["radios"], "is_admin": True,
           "os": "10.0.26100", "errors": [], "services": s["services"], "pnp": s["pnp"]}
    a = s["adapter"] or {}
    ip = s["ip"] or {}
    gws = [g for g in ip.get("gateways", []) if g]
    servers = ip.get("dns_servers", [])[: config.DNS_MAX_SERVERS]
    raws = {
        "C01": {"adapter": s["adapter"], "pnp": s["pnp"], "ctx_error": ""},
        "C02": {"netsh": {"rc": 0, "text": s["netsh"]}, "adapter_name": a.get("name"),
                "adapter_status": a.get("status"), "radios": s["radios"], "services": s["services"],
                "bss": s["bss"]},
        "C03": {"ip": s["ip"], "adapter": s["adapter"], "services": s["services"], "ctx_error": ""},
        "C04": {"gateway": gws[0] if gws else None, "ping": s["gw_ping"] if gws else None},
        "C05": {"target": config.EXTERNAL_TARGET, "ping": s["ext_ping"],
                "fallback_target": config.EXTERNAL_FALLBACK, "fallback": s["ext_fallback"]},
        "C06": {"servers": servers, "mode": dns_mode(ip), "source": dns_source(ip),
                "names": list(config.DNS_NAMES), "results": s["dns"] if servers else [],
                "control": s["dns_control"] if servers else None,
                "dnscache_stopped": any(x["name"] == "Dnscache" and x["status"] != "Running" for x in s["services"])},
        "C07": {"results": s["web"], "probe": s["probe"]},
        "C08": s["settings"] | {"watch_domains": list(config.WATCH_DOMAINS), "wifi_index": a.get("index"),
                                "wifi_gateway": gws[0] if gws else None, "dns_servers": servers},
        "C09": s["wlanlog"],
        "C10": s["power"] | {"driver": {"desc": a.get("desc"), "version": a.get("driver_version"),
                                        "date": a.get("driver_date")}},
    }
    if a.get("index") is None:
        raws["C10"] = {"collect_error": "와이파이 어댑터가 없어 절전 설정을 읽을 수 없음"}
    return ctx, raws


def _offline(s):
    """인터넷이 전혀 안 될 때 연결 확인·대조 DNS도 실패"""
    s["probe"] = {"status": 0, "body": "", "location": "", "date": "", "skew_sec": None, "error": "연결 실패"}
    s["dns_control"] = {"server": "1.1.1.1", "name": "naver.com", "ok": False, "ms": 2000, "error": "시간 초과"}


# ------------------------------------------------------------------ 고장 시나리오
def _f01(s):  # DNS를 1.2.3.4로
    s["ip"].update(dns_servers=["1.2.3.4"], dns_static="1.2.3.4")
    s["dns"] = dns_results(["1.2.3.4"], ok=False, ms=2010, error="작업 시간 제한이 초과되었습니다")
    s["web"] = [web_result(u, ok=False, ms=2300, status="NameResolutionFailure",
                           error="원격 이름을 확인할 수 없습니다.", tcp_direct=False) for u in config.WEB_URLS]


def _f24(s):  # Windows 11 설정 앱에서 이 와이파이만 DNS를 수동으로 (어댑터 NameServer는 비어 있음)
    _f01(s)
    s["ip"].update(dns_servers=["192.193.194.195"], dns_static="", dns_profile="192.193.194.195")
    s["dns"] = dns_results(["192.193.194.195"], ok=False, ms=2010, error="작업 시간 제한이 초과되었습니다")


def _f02(s):  # 게이트웨이를 틀린 주소로 (수동 IP)
    s["ip"].update(addresses=[{"address": "192.168.0.200", "prefix": 24, "origin": "Manual", "state": "Preferred"}],
                   dhcp="Disabled", gateways=["192.168.0.254"], dns_static="192.168.0.1", dhcp_server="")
    s["gw_ping"] = ping("192.168.0.254", lost=50)
    s["ext_ping"] = ping(config.EXTERNAL_TARGET, lost=50)
    s["ext_fallback"] = ping(config.EXTERNAL_FALLBACK, sent=10, lost=10)
    s["web"] = [web_result(u, ok=False, ms=6000, status="Timeout", error="작업 시간을 초과했습니다.",
                           tcp_direct=False) for u in config.WEB_URLS]
    _offline(s)


def _f03(s):  # 존재하지 않는 프록시
    s["settings"]["proxy"].update(enabled=True, server="10.255.255.1:8080", host="10.255.255.1", port=8080,
                                  reachable=False)
    s["web"] = [web_result(u, ok=False, ms=2100, status="ConnectFailure", error="원격 서버에 연결할 수 없습니다.",
                           via_proxy=True, proxy="http://10.255.255.1:8080/", tcp_direct=True)
                for u in config.WEB_URLS]


def _f04(s):  # hosts에 naver.com → 0.0.0.0
    s["settings"]["hosts"]["entries"] = [{"line": 23, "ip": "0.0.0.0", "names": ["naver.com"]},
                                         {"line": 24, "ip": "0.0.0.0", "names": ["www.naver.com"]}]
    s["web"][0] = web_result(config.WEB_URLS[0], ok=False, ms=30, status="ConnectFailure",
                             error="원격 서버에 연결할 수 없습니다.", tcp_direct=False)


def _f05(s):  # 와이파이 어댑터 비활성화
    s["adapter"].update(status="Disabled", admin_status="Down", media_state="Disconnected", link_speed="0 bps")
    s["ip"] = {"addresses": [], "dhcp": "Enabled", "connection_state": "Disconnected", "gateways": [],
               "dns_servers": [], "dns_static": "", "dns_dhcp": "", "dhcp_server": ""}
    s["radios"] = [{"kind": "Bluetooth", "state": "Off", "name": "Bluetooth"}]
    _offline(s)
    s["netsh"] = "\r\n시스템에 무선 인터페이스가 없습니다.\r\n"
    s["ext_ping"] = {"target": config.EXTERNAL_TARGET, "sent": 10, "received": 0, "rtts": [],
                     "statuses": {"Exception": 10}, "stopped_early": True, "error": "일반 오류"}
    s["ext_fallback"] = dict(s["ext_ping"], target=config.EXTERNAL_FALLBACK)
    s["web"] = [web_result(u, ok=False, ms=15, status="NameResolutionFailure", error="원격 이름을 확인할 수 없습니다.",
                           tcp_direct=False) for u in config.WEB_URLS]


def _f06(s):  # 브라우저 나가는 연결 차단 규칙
    s["settings"]["firewall"]["outbound_block_rules"].append({
        "name": "NetDoc F06 test block", "group": "", "profile": "Any",
        "program": r"C:\Program Files\Google\Chrome\Application\chrome.exe", "package": "",
        "protocol": "Any", "remote_port": "Any", "remote_addr": "Any"})


def _f07(s):  # 2.4GHz + 블루투스, 공유기에서 멀어짐
    s["netsh"] = netsh_ko(signal=58, band="2.4 GHz", channel=6, radio="802.11n", rx=72, tx=65, bssid="70:5d:cc:aa:bb:cb")
    # 멀어지면 5GHz가 먼저 약해진다: 같은 공유기의 5GHz는 40%라 옮겨 갈 후보가 아님 (P24 아님)
    s["bss"] = bss_state({"ssid": "AY_WiFi", "bssid": "70:5d:cc:aa:bb:cb", "profile": "AY_WiFi", "quality": 58,
                          "phy": 7, "rx_kbps": 72000, "tx_kbps": 65000, "state": 1},
                         [bss_entry("70:5d:cc:aa:bb:cb", 58, 2437), bss_entry("70:5d:cc:aa:bb:cc", 40, 5745)])
    s["radios"] = [{"kind": "WiFi", "state": "On", "name": "Wi-Fi"},
                   {"kind": "Bluetooth", "state": "On", "name": "Bluetooth"}]
    s["gw_ping"] = ping("192.168.0.1", lost=3, avg=41, jitter=25)
    s["ext_ping"] = ping(config.EXTERNAL_TARGET, lost=3, avg=78, jitter=30)


def _f08(s):  # 와이파이 절전 켜기 (최대 절전)
    s["power"]["plan"] = {"ac": 3, "dc": 3}


def _f09(s):  # 핫스팟 데이터 끄기 (연결은 유지)
    s["netsh"] = netsh_ko(ssid="Hotspot_Test", signal=96, band="5 GHz", channel=36, radio="802.11ac", rx=433, tx=433)
    s["ip"].update(addresses=[{"address": "172.20.10.4", "prefix": 28, "origin": "Dhcp", "state": "Preferred"}],
                   gateways=["172.20.10.1"], dns_servers=["172.20.10.1"], dns_dhcp="172.20.10.1",
                   dhcp_server="172.20.10.1")
    s["gw_ping"] = ping("172.20.10.1", avg=6, jitter=3)
    s["ext_ping"] = ping(config.EXTERNAL_TARGET, lost=50)
    s["ext_fallback"] = ping(config.EXTERNAL_FALLBACK, sent=10, lost=10)
    s["dns"] = dns_results(["172.20.10.1"], ok=False, ms=45, error="DNS 서버 오류")
    _offline(s)
    s["web"] = [web_result(u, ok=False, ms=60, status="NameResolutionFailure", error="원격 이름을 확인할 수 없습니다.",
                           tcp_direct=False) for u in config.WEB_URLS]


def _f10(s):  # 정상
    pass


def _x05(s):  # 학교망: 8.8.8.8 ping만 일부 손실(6%), 웹·다운로드는 정상 (학교 실제 PC 11/9)
    s["ext_ping"] = ping(config.EXTERNAL_TARGET, lost=3, avg=38, jitter=6)


def _x06(s):  # DNS 정책(NRPT)이 google.com만 없는 DNS로 보냄 (11/11 시험 세트 H3과 같은 종류). 처방이 없어 AI가 안내
    s["settings"]["nrpt"] = [{"namespace": ".google.com", "servers": "10.255.255.1"}]
    s["web"][1] = web_result(config.WEB_URLS[1], ok=False, ms=2300, status="NameResolutionFailure",
                             error="원격 이름을 확인할 수 없습니다.", tcp_direct=False)
    if "probes" in s:
        for site in s["probes"]["probe_sites"]["sites"]:
            if site["host"] == "www.google.com":
                site.update(dns_ok=False, tcp_ok=False, ips=[], ip="", ms=None, error="dns: no such host")


def _x07(s):  # 방화벽이 모든 프로그램의 53번 포트(DNS)를 막음 (시험 세트 H2와 같은 종류). 추가 검사로 규칙을 찾음
    for proto in ("UDP", "TCP"):
        s["settings"]["firewall"]["outbound_block_rules"].append({
            "name": f"NetDoc X07 block DNS {proto}", "group": "", "profile": "Any", "program": "Any", "package": "",
            "protocol": proto, "remote_port": "53", "remote_addr": "Any"})
    s["dns"] = dns_results(["192.168.0.1"], ok=False, ms=2000, error="작업 시간 제한이 초과되었습니다")
    s["dns_control"] = {"server": config.DNS_CONTROL, "ok": False, "ms": 2000, "error": "작업 시간 제한이 초과되었습니다"}
    s["web"] = [web_result(u, ok=False, ms=2300, status="NameResolutionFailure", error="원격 이름을 확인할 수 없습니다.",
                           tcp_direct=False) for u in config.WEB_URLS]
    if "probes" in s:
        for site in s["probes"]["probe_sites"]["sites"]:
            site.update(dns_ok=False, tcp_ok=False, ips=[], ip="", ms=None, error="dns: timeout")
        for pt in s["probes"]["probe_ports"]["ports"]:
            if pt["port"] == 53:
                pt.update(ok=False, ms=None, error="timeout")


def _x08(s):  # 검사 10가지는 정상인데 유튜브만 막힘 (방화벽이 유튜브 주소만). 사용자가 '유튜브만 안 열려요'라고 말하는 경우
    s["settings"]["firewall"]["outbound_block_rules"].append({
        "name": "NetDoc X08 block YouTube", "group": "", "profile": "Any", "program": "Any", "package": "",
        "protocol": "Any", "remote_port": "Any", "remote_addr": "142.250.207.0/24"})
    if "probes" in s:
        for site in s["probes"]["probe_sites"]["sites"]:
            if site["host"] == "www.youtube.com":
                site.update(tcp_ok=False, ms=None, error="tcp: no answer in 3 s")


def _school_down(s):  # 안양대 서버 장애: 바깥은 되는데 학교 사이트가 모두 시간 초과
    if "probes" in s:
        for u in SCHOOL_URLS:
            s["probes"]["school_web"][u] = web_result(u, ok=False, ms=6000, status="Timeout", error="작업 시간 초과",
                                                      tcp_direct=False)


def _school_dns(s):  # 받은 DNS가 안양대 주소만 못 찾음 (공용 DNS로는 찾아짐) → P19로 고침
    if "probes" in s:
        for u in SCHOOL_URLS:
            s["probes"]["school_web"][u] = web_result(u, ok=False, ms=40, status="NameResolutionFailure",
                                                      error="원격 이름을 확인할 수 없습니다.", tcp_direct=False)
        s["probes"]["dns_fail"] = {"192.168.0.1": [u.split("//")[1].strip("/") for u in SCHOOL_URLS]}


def _school_partial(s):  # 포털만 장애 (홈페이지·학사 시스템은 열림)
    if "probes" in s:
        u = SCHOOL_URLS[1]
        s["probes"]["school_web"][u] = web_result(u, ok=True, code=503, ms=900)


def _x01(s):  # 절전 해제 직후 반복 끊김 + 절전 켜짐 (Modelfile 예시 3과 같은 상황)
    s["power"]["plan"] = {"ac": 3, "dc": 3}
    wlan, power = [], []
    for i in range(12):
        r = NOW - timedelta(hours=6 * i + 3)
        power.append({"t": _t(r - timedelta(minutes=40)), "kind": "sleep", "id": 506})
        power.append({"t": _t(r), "kind": "resume", "id": 507})
        wlan.append(wlan_event(r + timedelta(seconds=25), 8001))
        wlan.append(wlan_event(r + timedelta(seconds=70), 8003, reason="드라이버가 연결을 끊었습니다.", code="0x50002"))
        wlan.append(wlan_event(r + timedelta(seconds=95), 8001))
    s["wlanlog"]["wlan"] = sorted(wlan, key=lambda e: e["t"])
    s["wlanlog"]["power"] = sorted(power, key=lambda e: e["t"])


def _x02(s):  # 공유기에서 IP를 못 받음 (169.254) (Modelfile 예시 1과 같은 상황)
    s["ip"].update(addresses=[{"address": "169.254.31.7", "prefix": 16, "origin": "WellKnown", "state": "Preferred"}],
                   gateways=[], dns_servers=[], dns_dhcp="", dhcp_server="")
    _offline(s)
    s["ext_ping"] = {"target": config.EXTERNAL_TARGET, "sent": 10, "received": 0, "rtts": [],
                     "statuses": {"DestinationNetworkUnreachable": 10}, "stopped_early": True, "error": ""}
    s["ext_fallback"] = dict(s["ext_ping"], target=config.EXTERNAL_FALLBACK)
    s["web"] = [web_result(u, ok=False, ms=20, status="NameResolutionFailure", error="원격 이름을 확인할 수 없습니다.",
                           tcp_direct=False) for u in config.WEB_URLS]


def _no_link(s, netsh=None):
    """와이파이가 연결되지 않은 상태 공통"""
    s["adapter"].update(status="Disconnected", media_state="Disconnected")
    s["netsh"] = netsh if netsh is not None else netsh_ko(connected=False)
    s["ip"] = {"addresses": [], "dhcp": "Enabled", "connection_state": "Disconnected", "gateways": [], "mtu": 1500,
               "dns_servers": [], "dns_static": "", "dns_dhcp": "", "dhcp_server": ""}
    s["ext_ping"] = {"target": config.EXTERNAL_TARGET, "sent": 10, "received": 0, "rtts": [],
                     "statuses": {"Exception": 10}, "stopped_early": True, "error": "일반 오류"}
    s["ext_fallback"] = dict(s["ext_ping"], target=config.EXTERNAL_FALLBACK)
    s["web"] = [web_result(u, ok=False, ms=15, status="NameResolutionFailure", error="원격 이름을 확인할 수 없습니다.",
                           tcp_direct=False) for u in config.WEB_URLS]
    _offline(s)


def _svc(s, name, status="Stopped", start="Disabled"):
    for x in s["services"]:
        if x["name"] == name:
            x.update(status=status, start=start)


def _f11(s):  # 비행기 모드·와이파이 끔
    s["radios"] = [{"kind": "WiFi", "state": "Off", "name": "Wi-Fi"}, {"kind": "Bluetooth", "state": "Off", "name": "Bluetooth"}]
    _no_link(s)


def _f12(s):  # WLAN AutoConfig 서비스 꺼짐
    _svc(s, "WlanSvc")
    _no_link(s, "The Wireless AutoConfig Service (wlansvc) is not running.\r\n")


def _f13(s):  # DHCP Client 서비스 꺼짐 (주소는 아직 남아 있음)
    _svc(s, "Dhcp")


def _f14(s):  # 어댑터 속성에서 IPv4 끔
    s["adapter"]["ipv4_binding"] = False
    s["ip"] = {"addresses": [], "dhcp": "", "connection_state": "", "gateways": [], "mtu": None,
               "dns_servers": [], "dns_static": "", "dns_dhcp": "", "dhcp_server": ""}
    s["ext_ping"] = {"target": config.EXTERNAL_TARGET, "sent": 10, "received": 0, "rtts": [],
                     "statuses": {"Exception": 10}, "stopped_early": True, "error": "일반 오류"}
    s["ext_fallback"] = dict(s["ext_ping"], target=config.EXTERNAL_FALLBACK)
    s["web"] = [web_result(u, ok=False, ms=15, status="NameResolutionFailure", error="원격 이름을 확인할 수 없습니다.",
                           tcp_direct=False) for u in config.WEB_URLS]
    _offline(s)


def _f15(s):  # 장치 관리자에서 와이파이 사용 안 함
    s["adapter"] = None
    s["pnp"] = [{"name": "Intel(R) Wi-Fi 6E AX211 160MHz", "status": "Error", "problem": 22}]
    s["radios"] = [{"kind": "Bluetooth", "state": "Off", "name": "Bluetooth"}]
    s["netsh"] = "\r\n시스템에 무선 인터페이스가 없습니다.\r\n"
    s["ip"] = None
    s["ext_ping"] = {"target": config.EXTERNAL_TARGET, "sent": 10, "received": 0, "rtts": [],
                     "statuses": {"Exception": 10}, "stopped_early": True, "error": "일반 오류"}
    s["ext_fallback"] = dict(s["ext_ping"], target=config.EXTERNAL_FALLBACK)
    s["web"] = [web_result(u, ok=False, ms=15, status="NameResolutionFailure", error="원격 이름을 확인할 수 없습니다.",
                           tcp_direct=False) for u in config.WEB_URLS]
    _offline(s)


def _f16(s):  # PC 시계 400일 빠름 → HTTPS 인증서 오류
    s["probe"].update(skew_sec=400 * 86400)
    s["web"] = [web_result(u, ok=False, ms=120, status="TrustFailure",
                           error="원격 인증서가 유효성 검사 절차에 따라 잘못되었습니다.", tcp_direct=True) for u in config.WEB_URLS]


def _f18(s):  # WinHTTP 프록시 (없는 서버)
    s["settings"]["winhttp"] = {"enabled": True, "server": "10.255.255.1:8080", "reachable": False}


def _f19(s):  # 수동 경로 0/1, 128/1 이 인터넷을 가로챔
    s["settings"]["routes"] += [{"dest": d, "next_hop": "192.168.0.253", "index": 12, "alias": "Wi-Fi", "metric": 26,
                                 "protocol": "NetMgmt", "if_status": "Up"} for d in ("0.0.0.0/1", "128.0.0.0/1")]
    s["ext_ping"] = ping(config.EXTERNAL_TARGET, lost=50)
    s["ext_fallback"] = ping(config.EXTERNAL_FALLBACK, sent=10, lost=10)
    s["web"] = [web_result(u, ok=False, ms=6000, status="Timeout", error="작업 시간을 초과했습니다.", tcp_direct=False)
                for u in config.WEB_URLS]
    _offline(s)


def _f20(s):  # MTU를 1280으로
    s["ip"]["mtu"] = 1280


def _f21(s):  # 자동 연결 끄고 연결 끊김 (저장된 와이파이는 범위 안)
    _no_link(s)


def _f22(s):  # 방화벽이 모든 나가는 연결을 기본 차단
    for p in s["settings"]["firewall"]["profiles"]:
        p["default_outbound"] = "Block"
    s["gw_ping"] = ping("192.168.0.1", lost=50)
    s["ext_ping"] = ping(config.EXTERNAL_TARGET, lost=50)
    s["ext_fallback"] = ping(config.EXTERNAL_FALLBACK, sent=10, lost=10)
    s["dns"] = dns_results(["192.168.0.1"], ok=False, ms=2000, error="시간 초과")
    s["web"] = [web_result(u, ok=False, ms=40, status="ConnectFailure", error="액세스 권한에 의해 숨겨진 소켓",
                           tcp_direct=False) for u in config.WEB_URLS]
    _offline(s)


def _f23(s):  # 환경 변수 HTTPS_PROXY (없는 서버)
    s["settings"]["env_proxy"] = [{"scope": "Machine", "name": "HTTPS_PROXY", "value": "http://10.255.255.1:8080",
                                   "reachable": False}]


def _f25(s):  # 거실 공유기(약함)에 붙은 채 방 안의 같은 이름 메시 공유기를 두고 있음
    s["netsh"] = netsh_ko(signal=42, channel=36, rx=144, tx=130, bssid="70:5d:cc:11:22:33")
    s["bss"] = bss_state({"ssid": "AY_WiFi", "bssid": "70:5d:cc:11:22:33", "profile": "AY_WiFi", "quality": 42,
                          "phy": 10, "rx_kbps": 144000, "tx_kbps": 130000, "state": 1},
                         [bss_entry("70:5d:cc:11:22:33", 42, 5180), bss_entry("70:5d:cc:11:22:32", 51, 2437),
                          bss_entry("70:5d:cc:aa:bb:cc", 86, 5745), bss_entry("88:36:6c:01:02:03", 64, 5180, ssid="KT_GiGA_5G")])
    s["gw_ping"] = ping("192.168.0.1", avg=9, jitter=6)


def _f26(s):  # 공유기가 2.4GHz·5GHz를 다른 이름으로 내보내는데 2.4GHz 쪽에 붙음 (한국 통신사 공유기에 흔함)
    s["netsh"] = netsh_ko(ssid="AY_WiFi_2.4G", signal=74, band="2.4 GHz", channel=3, radio="802.11n", rx=144, tx=144,
                          bssid="70:5d:cc:aa:bb:cd")
    s["bss"] = bss_state({"ssid": "AY_WiFi_2.4G", "bssid": "70:5d:cc:aa:bb:cd", "profile": "AY_WiFi_2.4G", "quality": 74,
                          "phy": 7, "rx_kbps": 144000, "tx_kbps": 144000, "state": 1},
                         [bss_entry("70:5d:cc:aa:bb:cd", 74, 2422, ssid="AY_WiFi_2.4G"),
                          bss_entry("70:5d:cc:aa:bb:ce", 72, 5180, ssid="AY_WiFi_5G"),
                          bss_entry("88:36:6c:01:02:03", 64, 5180, ssid="KT_GiGA_5G")],
                         profiles=["AY_WiFi_2.4G", "AY_WiFi_5G"])
    s["gw_ping"] = ping("192.168.0.1", lost=1, avg=14, jitter=9)


def _f27(s):  # 방화벽이 나가는 ping(ICMPv4)만 막음: 웹·DNS는 정상 (보안 프로그램·회사 PC에서 흔함)
    s["settings"]["firewall"]["outbound_block_rules"].append({
        "name": "NetDoc F27 block outgoing ping", "group": "", "profile": "Any", "program": "Any", "package": "",
        "protocol": "ICMPv4", "remote_port": "Any", "remote_addr": "Any"})
    s["gw_ping"] = ping("192.168.0.1", lost=50)
    s["ext_ping"] = ping(config.EXTERNAL_TARGET, lost=50)
    s["ext_fallback"] = ping(config.EXTERNAL_FALLBACK, sent=10, lost=10)


GOOGLE_RANGES = "142.250.0.0/15,172.217.0.0/16,216.58.192.0/19,74.125.0.0/16"


def _f28(s):  # 방화벽이 특정 사이트(구글·유튜브) 주소 대역만 막음. 규칙만으로는 원인 미확인 → AI 정밀 진단이 필요한 사례
    s["settings"]["firewall"]["outbound_block_rules"].append({
        "name": "NetDoc F28 block Google addresses", "group": "", "profile": "Any", "program": "Any", "package": "",
        "protocol": "Any", "remote_port": "Any", "remote_addr": GOOGLE_RANGES})
    s["web"][1] = web_result(config.WEB_URLS[1], ok=False, ms=21000, status="ConnectFailure",
                             error="연결된 구성원으로부터 응답이 없어 연결하지 못했습니다.", tcp_direct=False)
    if "probes" in s:
        for site in s["probes"]["probe_sites"]["sites"]:
            if site["host"] in ("www.google.com", "www.youtube.com"):
                site.update(tcp_ok=False, ms=None, error="tcp: no answer in 3 s")


def _x03(s):  # 카페·학교 와이파이 로그인 필요 (캡티브 포털)
    s["probe"] = {"status": 302, "body": "", "location": "http://login.wifi-portal.example/auth?mac=xx", "date": "",
                  "skew_sec": None, "error": ""}
    s["ext_ping"] = ping(config.EXTERNAL_TARGET, lost=50)
    s["ext_fallback"] = ping(config.EXTERNAL_FALLBACK, sent=10, lost=10)
    s["web"] = [web_result(u, ok=False, ms=300, status="TrustFailure", error="인증서 이름 불일치", tcp_direct=True)
                for u in config.WEB_URLS]


def _x04(s):  # 학교에서 받은 DNS 서버만 죽음 (실제 사례: 191.191.191.191), 공용 DNS는 됨
    s["ip"].update(dns_servers=["191.191.191.191"], dns_dhcp="191.191.191.191")
    s["dns"] = dns_results(["191.191.191.191"], ok=False, ms=2000, error="This operation returned because the timeout period expired")
    s["web"] = [web_result(u, ok=False, ms=2300, status="NameResolutionFailure", error="원격 이름을 확인할 수 없습니다.",
                           tcp_direct=False) for u in config.WEB_URLS]


# id: (설명, 만드는 함수, 기대 결과)
SCENARIOS = {
    "F01": ("DNS 오설정 (1.2.3.4)", _f01, {"root": "C06", "rx": ["P01"]}),
    "F02": ("잘못된 수동 IP (게이트웨이 오류)", _f02, {"root": "C03", "rx": ["P04"]}),
    "F03": ("존재하지 않는 프록시", _f03, {"root": "C08", "rx": ["P05"]}),
    "F04": ("hosts 차단 (naver.com → 0.0.0.0)", _f04, {"root": "C08", "rx": ["P11"]}),
    "F05": ("와이파이 어댑터 꺼짐", _f05, {"root": "C01", "rx": ["P07"]}),
    "F06": ("방화벽이 브라우저 차단", _f06, {"root": "C08", "rx": ["P12"]}),
    "F07": ("무선 손실 (2.4GHz + 블루투스)", _f07, {"root": "C04", "rx": ["P09", "P10"]}),
    "F08": ("와이파이 절전 켜짐", _f08, {"root": "C10", "rx": ["P08"]}),
    "F09": ("상위 구간 문제 (핫스팟 데이터 끔)", _f09, {"root": "C05", "rx": ["P13"]}),
    "F10": ("정상", _f10, {"root": "", "rx": []}),
    "X01": ("절전 해제 직후 반복 끊김", _x01, {"root": "C10", "rx": ["P08"]}),
    "X02": ("IP 못 받음 (169.254)", _x02, {"root": "C03", "rx": ["P03", "P06"]}),
    "F11": ("비행기 모드·와이파이 끔", _f11, {"root": "C02", "rx": ["P14", "P06"]}),
    "F12": ("WLAN 서비스 꺼짐", _f12, {"root": "C02", "rx": ["P15", "P06"]}),
    "F13": ("DHCP 클라이언트 서비스 꺼짐", _f13, {"root": "C03", "rx": ["P15"]}),
    "F14": ("어댑터 속성에서 IPv4 끔", _f14, {"root": "C03", "rx": ["P16"]}),
    "F15": ("장치 관리자에서 와이파이 끔", _f15, {"root": "C01", "rx": ["P07"]}),
    "F16": ("PC 시계 틀림 (HTTPS 실패)", _f16, {"root": "C07", "rx": ["P18"]}),
    "F18": ("WinHTTP 프록시 (없는 서버)", _f18, {"root": "C08", "rx": ["P05"]}),
    "F19": ("수동 경로가 인터넷 가로챔", _f19, {"root": "C08", "rx": ["P20"]}),
    "F20": ("MTU 1280", _f20, {"root": "C03", "rx": ["P21"]}),
    "F21": ("자동 연결 꺼짐 + 연결 끊김", _f21, {"root": "C02", "rx": ["P06"]}),
    "F22": ("방화벽 나가는 연결 기본 차단", _f22, {"root": "C08", "rx": ["P23"]}),
    "F23": ("환경 변수 프록시 (없는 서버)", _f23, {"root": "C08", "rx": ["P05"]}),
    "F24": ("설정 앱의 와이파이별 DNS 수동 (192.193.194.195)", _f24, {"root": "C06", "rx": ["P01"]}),
    "F25": ("같은 이름의 더 센 공유기를 두고 먼 공유기에 붙음", _f25, {"root": "C02", "rx": ["P24"]}),
    "F26": ("같은 공유기의 5GHz 와이파이(다른 이름)를 두고 2.4GHz에 붙음", _f26, {"root": "C04", "rx": ["P25", "P09", "P10"]}),
    "F27": ("방화벽이 나가는 ping만 막음 (웹은 됨)", _f27, {"root": "C08", "rx": ["P12"]}),
    # 규칙만으로는 원인 미확인(P02·P22). 정답은 C08 P12: AI 정밀 진단(사이트별 연결 + 방화벽 규칙 자세히)으로 찾음
    "F28": ("방화벽이 구글 주소 대역만 막음", _f28, {"root": "C07", "rx": ["P02", "P22"]}),
    "X03": ("와이파이 로그인 필요 (캡티브 포털)", _x03, {"root": "C07", "rx": ["P17"]}),
    "X04": ("받은 DNS 서버만 고장 (학교 사례)", _x04, {"root": "C06", "rx": ["P19", "P13"]}),
    "X05": ("외부 ping만 일부 손실 (웹은 정상, 학교 사례)", _x05, {"root": "C05", "rx": []}),
    # 규칙만으로는 원인 미확인. AI가 NRPT를 짚고 직접 고치는 안내를 씀 (처방 없음)
    "X06": ("DNS 정책(NRPT)이 google.com만 없는 DNS로 보냄", _x06, {"root": "C07", "rx": ["P02", "P22"]}),
    # 규칙만으로는 'DNS 서버 응답 없음'. 추가 검사(방화벽 규칙 자세히)가 53번 포트 차단 규칙을 찾으면 규칙이 확정
    "X07": ("방화벽이 DNS(53번 포트)만 막음", _x07, {"root": "C06", "rx": ["P02"]}),
    # 검사 10가지는 정상. 증상('유튜브만 안 열려요')으로 AI가 사이트별 연결을 보면 방화벽 규칙이 나옴
    "X08": ("방화벽이 유튜브 주소만 막음 (검사는 정상)", _x08, {"root": "", "rx": []}),
    # 안양대 모드 (검사 10가지는 정상, 학교 사이트 비교에서만 드러남)
    "S01": ("안양대 서버 장애 (바깥은 정상)", _school_down, {"root": "", "rx": []}),
    "S02": ("받은 DNS가 안양대 주소만 못 찾음", _school_dns, {"root": "", "rx": []}),
    "S03": ("안양대 포털만 장애", _school_partial, {"root": "", "rx": []}),
}


# 시뮬레이션에서 '실제로 고치는' 처방 (처방 엔진 개발용). F06(안내), F09(신고서), F10은 설정으로 못 고침
FIX = {"F01": "P01", "F02": "P04", "F03": "P05", "F04": "P11", "F05": "P07", "F07": "P09", "F08": "P08",
       "X01": "P08", "X02": "P03", "F11": "P14", "F12": "P15", "F13": "P15", "F14": "P16", "F15": "P07", "F16": "P18",
       "F18": "P05", "F19": "P20", "F20": "P21", "F21": "P06", "F22": "P23", "F23": "P05", "F24": "P01", "F25": "P24", "F26": "P25", "X04": "P19", "S02": "P19"}


def scenario(name: str) -> tuple[dict, dict]:
    key = name.upper()
    if key not in SCENARIOS:
        raise KeyError(f"없는 시나리오: {name} (가능: {', '.join(SCENARIOS)})")
    s = copy.deepcopy(base_state())
    SCENARIOS[key][1](s)
    return assemble(s)
