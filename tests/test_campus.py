"""주변 공유기 목록 읽기 (modes/campus.py)"""
from modes import campus


def test_nearby_lists_current_first_then_strongest():
    scan = {"bss": [{"ssid": "A", "bssid": "AA:00:00:00:00:01", "quality": 40},
                    {"ssid": "B", "bssid": "aa:00:00:00:00:02", "quality": 90},
                    {"ssid": "B", "bssid": "aa:00:00:00:00:02", "quality": 70},
                    {"ssid": "C", "bssid": "aa:00:00:00:00:03", "quality": 60}]}
    n = campus.nearby(scan, "AA:00:00:00:00:01")
    assert [a["bssid"] for a in n] == ["aa:00:00:00:00:01", "aa:00:00:00:00:02", "aa:00:00:00:00:03"]
    assert n[0]["current"] and n[1]["quality"] == 90 and len(campus.nearby(scan, None, limit=2)) == 2


def test_connectable_keeps_saved_wifi_only():
    scan = {"profiles": ["ANYANG_UNIV"],
            "bss": [{"ssid": "ANYANG_UNIV", "bssid": "44:1e:98:48:c4:fc", "quality": 83},
                    {"ssid": "[LG_CeilingCassette A/C]888d", "bssid": "ca:dd:6a:09:88:8d", "quality": 97},
                    {"ssid": "AYU_Guest", "bssid": "44:1e:98:08:c4:fc", "quality": 90},
                    {"ssid": "ANYANG_UNIV", "bssid": "44:1e:98:24:b6:88", "quality": 90},
                    {"ssid": "", "bssid": "11:22:33:44:55:66", "quality": 99}]}
    from assist.net import normalize      # 넷닥이 기록하는 공유기 목록: 저장된 와이파이만 (핫스팟·에어컨 이름은 안 남김)
    aps = normalize(scan | {"current": {"bssid": "44:1e:98:48:c4:fc", "ssid": "ANYANG_UNIV", "state": 1}})["aps"]
    assert [a["bssid"] for a in aps] == ["44:1e:98:48:c4:fc", "44:1e:98:24:b6:88"]


