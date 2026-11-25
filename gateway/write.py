"""도구 게이트웨이 - 설정을 바꾸는 처방 명령 (P01~P11).

읽기 명령과 같은 규칙(화이트리스트, 인자 검사, 문자열 이어 붙이기 금지)에 더해
- 사용자가 승인한 경우에만 실행 (Gateway.run(..., approved=True))
- 감사 기록에 kind='write', 승인 여부, 처방을 고른 주체(ai/rule)를 남긴다
P12(방화벽 안내)와 P13(신고서)은 설정을 바꾸지 않아 명령이 없다.
"""
from __future__ import annotations

import re

from .readonly import CATALOG, GatewayError, PsCommand, v_guid, v_host, v_int, v_ipv4, v_list, v_mac

ACTIONS = ("backup", "apply", "restore")


def v_choice(*allowed: str):
    def check(x) -> str:
        if str(x) not in allowed:
            raise GatewayError(f"허용되지 않는 값: {x!r} (가능: {', '.join(allowed)})")
        return str(x)
    return check


_BAD = re.compile(r'[\x00-\x1f"`$;&|<>]')


def v_name(max_len: int):
    """어댑터 이름·와이파이 프로필 이름. 따옴표·제어문자·셸 기호는 거부."""
    def check(x) -> str:
        s = str(x)
        if not 1 <= len(s) <= max_len or _BAD.search(s) or s.startswith("-"):
            raise GatewayError(f"이름 형식 오류: {x!r}")
        return s
    return check


def v_hosts_backup(x) -> str:
    s = str(x).strip()
    if not re.fullmatch(r"[A-Za-z]:\\Windows\\System32\\drivers\\etc\\hosts\.netdoc-\d{8}-\d{6}\.bak", s, re.I):
        raise GatewayError(f"hosts 백업 파일 경로가 아님: {x!r}")
    return s


def v_backup_file(x) -> str:
    s = str(x).strip()
    if not re.fullmatch(r"[A-Za-z]:\\ProgramData\\NetDoc\\backup\\P\d{2}-\d{8}-\d{6}\.json", s, re.I):
        raise GatewayError(f"넷닥 백업 파일 경로가 아님: {x!r}")
    return s


def v_route(x) -> str:
    s = str(x).strip()
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}/\d{1,2}_\d{1,3}(\.\d{1,3}){3}_\d{1,7}", s):
        raise GatewayError(f"경로 형식 오류: {x!r}")
    return s


IDX = v_int(0, 1_000_000)
ACT = v_choice(*ACTIONS)


def _rx(script: str, params: dict, required=("Action",), timeout=90) -> PsCommand:
    return PsCommand(script, {"Action": ACT, **params}, required=required, timeout=timeout,
                     base="prescriptions", write=True)


WRITE_CATALOG = {
    "rx_P01": _rx("P01_dns_auto.ps1", {"Index": IDX, "Servers": v_list(v_ipv4, 4), "BackupFile": v_backup_file},
                  ("Action", "Index")),
    "rx_P02": _rx("P02_dns_flush.ps1", {}),
    "rx_P03": _rx("P03_ip_renew.ps1", {"Index": IDX}, ("Action", "Index"), timeout=120),
    "rx_P04": _rx("P04_ip_auto.ps1", {"Index": IDX, "Address": v_ipv4, "Prefix": v_int(1, 32), "Gateway": v_ipv4,
                                      "Servers": v_list(v_ipv4, 4)}, ("Action", "Index"), timeout=120),
    "rx_P05": _rx("P05_proxy_off.ps1", {"Targets": v_list(v_choice("wininet", "winhttp", "env"), 3),
                                        "BackupFile": v_backup_file}),
    "rx_P06": _rx("P06_wifi_reconnect.ps1", {"Name": v_name(64), "WifiProfile": v_name(64)}, ("Action", "Name"),
                  timeout=120),
    "rx_P07": _rx("P07_adapter_restart.ps1", {"Index": IDX}, timeout=120),
    "rx_P08": _rx("P08_wifi_powersave_off.ps1", {"Ac": v_int(0, 3), "Dc": v_int(0, 3)}),
    "rx_adv": _rx("adv_prop.ps1", {"Index": IDX, "Keyword": v_choice("RoamingPreferredBandType", "MIMOPowerSaveMode"),
                                   "Value": v_int(0, 100000)}, ("Action", "Index", "Keyword"), timeout=120),
    "rx_P11": _rx("P11_hosts_disable.ps1", {"Lines": v_list(v_int(1, 100000), 50), "Domains": v_list(v_host, 20),
                                            "BackupFile": v_hosts_backup}),
}

WRITE_CATALOG.update({
    "rx_P14": _rx("P14_wifi_radio_on.ps1", {}, timeout=60),
    "rx_P15": _rx("P15_services_on.ps1", {"Services": v_list(v_choice("WlanSvc", "Dhcp", "Dnscache"), 3),
                                          "BackupFile": v_backup_file}, timeout=90),
    "rx_P16": _rx("P16_ipv4_on.ps1", {"Index": IDX}, ("Action", "Index")),
    "rx_P18": _rx("P18_time_sync.ps1", {}, timeout=90),
    "rx_P19": _rx("P19_dns_public.ps1", {"Index": IDX, "Servers": v_list(v_ipv4, 4)}, ("Action", "Index")),
    "rx_P20": _rx("P20_routes_remove.ps1", {"Routes": v_list(v_route, 20), "BackupFile": v_backup_file}),
    "rx_P21": _rx("P21_mtu_default.ps1", {"Index": IDX, "Mtu": v_int(576, 9000)}, ("Action", "Index")),
    "rx_P22": _rx("P22_network_reset.ps1", {}, timeout=120),
    "rx_P23": _rx("P23_firewall_default.ps1", {"BackupFile": v_backup_file}),
    # 스캔 4초 + 연결 대기 최대 20초 (되돌릴 때는 원래 공유기 20초 + 아무 공유기 20초)
    # release: 공유기를 고른 뒤 '이 공유기에만' 묶인 연결을 풀어 Windows가 다시 옮겨 다닐 수 있게 (11/9)
    # Fresh=1: 넷닥이 방금 스캔한 목록을 써서 P24가 다시 스캔하지 않음 (약 4초 줄임, 11/25 실제 PC에서 연결까지 40초)
    "rx_P24": _rx("P24_bssid_switch.ps1", {"Action": v_choice(*ACTIONS, "release"), "Bssid": v_mac,
                                            "WifiProfile": v_name(64), "Guid": v_guid, "Fresh": v_int(0, 1)},
                  timeout=75),
    # P25: 같은 공유기의 다른 이름(5GHz) 와이파이로. 저장된 프로필 + 공유기 주소 지정 연결이라 P24 스크립트와 같음
    "rx_P25": _rx("P24_bssid_switch.ps1", {"Bssid": v_mac, "WifiProfile": v_name(64), "Guid": v_guid}, timeout=75),
})

CATALOG.update(WRITE_CATALOG)
