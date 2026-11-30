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
