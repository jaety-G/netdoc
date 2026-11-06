"""netsh wlan show interfaces 파싱 (한국어/영어 Windows, 위치 권한 차단)."""
from checks.c02_wifi import judge, parse_netsh
from checks.models import Status
from checks.simulate import netsh_ko

EN = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    Description            : Intel(R) Wi-Fi 6E AX211 160MHz
    GUID                   : 5a1c2e7b-0c3d-4f1e-9a52-3b7c8d9e0f11
    Physical address       : 8c:b8:7e:12:34:56
    Interface type         : Primary
    State                  : connected
    SSID                   : AY_WiFi
    AP BSSID               : 70:5d:cc:aa:bb:cc
    Band                   : 2.4 GHz
    Channel                : 11
    Network type           : Infrastructure
    Radio type             : 802.11n
    Authentication         : WPA2-Personal
    Cipher                 : CCMP
    Connection mode        : Auto Connect
    Receive rate (Mbps)    : 144.4
    Transmit rate (Mbps)   : 144.4
    Signal                 : 35%
    Profile                : AY_WiFi

    Hosted network status  : Not available
"""

LOCATION_KO = """
네트워크 셸 명령에는 WLAN 정보에 액세스하기 위한 위치 권한이 필요합니다. 개인 정보 및 보안 설정의 위치 페이지에서 위치 서비스를 켜세요.
"""


def raw(text, status="Up", radios=None):
    return {"netsh": {"rc": 0, "text": text}, "adapter_name": "Wi-Fi", "adapter_status": status,
            "radios": radios if radios is not None else [{"kind": "WiFi", "state": "On"}]}


def test_parse_korean():
    b = parse_netsh(netsh_ko(signal=72, band="5 GHz", channel=149))[0]
    assert b["connected"] and b["signal_pct"] == 72 and b["band_norm"] == "5GHz" and b["channel_num"] == 149
    assert b["ssid"] == "AY_WiFi" and b["radio"] == "802.11ax"


def test_parse_english_weak_signal_is_problem():
    b = parse_netsh(EN)[0]
    assert b["connected"] and b["signal_pct"] == 35 and b["band_norm"] == "2.4GHz"
    f = judge(raw(EN))
    assert f.status == Status.PROBLEM and "약함" in f.summary


def test_band_from_channel_when_missing():
    text = EN.replace("    Band                   : 2.4 GHz\n", "").replace("Channel                : 11", "Channel                : 44")
    assert parse_netsh(text)[0]["band_norm"] == "5GHz"


def test_disconnected_korean():
    f = judge(raw(netsh_ko(connected=False), status="Disconnected"))
    assert f.status == Status.PROBLEM and f.summary.startswith("미연결")


def test_airplane_mode():
    f = judge(raw(netsh_ko(connected=False), radios=[{"kind": "WiFi", "state": "Off"}]))
    assert f.status == Status.PROBLEM and "꺼짐" in f.summary


def test_location_permission_blocked_but_connected():
    f = judge(raw(LOCATION_KO, status="Up"))
    assert f.status == Status.NORMAL and f.metrics["limited"] is True


def test_location_permission_blocked_and_down():
    f = judge(raw(LOCATION_KO, status="Disconnected"))
    assert f.status == Status.PROBLEM


def test_wlansvc_stopped():
    f = judge(raw("The Wireless AutoConfig Service (wlansvc) is not running.", status="Disconnected"))
    assert f.status == Status.PROBLEM and "서비스" in f.summary


def test_real_korean_win11_netsh():
    """실제 개발 노트북(Windows 26300, 한국어) 출력: '밴드', '송수신 장치 종류', 'Rssi'."""
    import json
    from pathlib import Path
    raw_ = json.loads((Path(__file__).parent / "fixtures" / "real_school_dns" / "C02.json").read_text(encoding="utf-8"))
    f = judge(raw_)
    assert f.status == Status.NORMAL
    assert f.metrics["band"] == "5GHz" and f.metrics["radio"] == "802.11ac" and f.metrics["channel"] == 36
    assert f.metrics["profile"] == "ANYANG_UNIV" and f.metrics["rssi"] == "-43" and f.metrics["signal"] == 92
