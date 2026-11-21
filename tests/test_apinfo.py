"""공유기 이름: 정보 요소(Cisco·Aruba·WPS)와 장소 별명"""
import base64

from modes import apinfo


def ie(eid, data):
    return bytes([eid, len(data)]) + data


def b64(*parts):
    return base64.b64encode(b"".join(parts)).decode()


def test_cisco_aironet_name():
    data = bytes(10) + b"ARI-3F-AP02".ljust(16, b"\x00") + bytes(4)
    raw = b64(ie(0, b"ANYANG_UNIV"), ie(133, data))
    assert apinfo.parse_ies(raw) == {"name": "ARI-3F-AP02", "source": "cisco"}


def test_aruba_name_and_wps_device_name():
    aruba = ie(221, b"\x00\x0b\x86" + b"\x03\x00" + b"LIB-2F-07")
    assert apinfo.parse_ies(b64(aruba))["name"] == "LIB-2F-07"
    wps = b"\x00\x50\xf2\x04" + b"\x10\x21\x00\x06ipTIME" + b"\x10\x23\x00\x07A2004MU"
    assert apinfo.parse_ies(b64(ie(221, wps))) == {"name": "ipTIME A2004MU", "source": "wps"}
    wps2 = b"\x00\x50\xf2\x04" + b"\x10\x11\x00\x08KT_GiGA1"
    assert apinfo.parse_ies(b64(ie(221, wps2)))["name"] == "KT_GiGA1"


def test_nothing_or_broken_gives_no_name():
    assert apinfo.parse_ies(None)["name"] is None
    assert apinfo.parse_ies("@@not base64@@")["name"] is None
    assert apinfo.parse_ies(b64(ie(0, b"x"), b"\xdd\x30\x00"))["name"] is None     # 잘린 요소


def test_labels_from_first_place_and_announced_names():
    recs = [
        {"id": 1, "place": "도서관 3층", "created_at": "2026-11-16T10:00", "bssid": "44:1e:98:48:aa:01"},
        {"id": 2, "place": "도서관 3층", "created_at": "2026-11-16T10:05", "bssid": "44:1e:98:48:bb:01"},
        {"id": 3, "place": "공학관", "created_at": "2026-11-16T11:00", "bssid": "44:1e:98:48:aa:05",
         "aps_info": {"70:5d:cc:00:00:01": {"name": "ENG-1F-AP01"}}},
        {"id": 4, "place": "공학관", "created_at": "2026-11-16T11:10", "bssid": "70:5d:cc:00:00:02"},
    ]
    names = apinfo.labels(recs)
    assert names[apinfo.group_key("44:1e:98:48:aa:01")] == "도서관 3층 공유기"
    assert names[apinfo.group_key("44:1e:98:48:bb:01")] == "도서관 3층 공유기 2"
    assert apinfo.name_of("44:1e:98:48:aa:05", names) == "도서관 3층 공유기"      # 같은 공유기의 다른 주소
    assert apinfo.name_of("70:5d:cc:00:00:02", names) == "ENG-1F-AP01"
    assert apinfo.name_of("aa:bb:cc:dd:ee:ff", names) is None
    assert apinfo.short("44:1e:98:48:aa:01") == "AA:01"
