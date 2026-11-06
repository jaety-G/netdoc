"""도구 게이트웨이: 화이트리스트·인자 검사·감사 기록."""
import json

import pytest

from gateway import Gateway, GatewayError


def test_unknown_command_rejected():
    with pytest.raises(GatewayError):
        Gateway().build("Remove-Item")


@pytest.mark.parametrize("target", [
    "8.8.8.8; Remove-Item C:\\", "8.8.8.8 -Count 9999", "$(calc)", "a&b", "-Target", "", "8.8.8.256",
])
def test_ping_target_injection_rejected(target):
    with pytest.raises(GatewayError):
        Gateway().build("ping", Target=target)


def test_unknown_or_missing_args_rejected():
    gw = Gateway()
    with pytest.raises(GatewayError):
        gw.build("ping", Target="8.8.8.8", Command="whoami")
    with pytest.raises(GatewayError):
        gw.build("ping", Count=5)
    with pytest.raises(GatewayError):
        gw.build("ping", Target="8.8.8.8", Count=100000)
    with pytest.raises(GatewayError):
        gw.build("wlan_interfaces", x=1)


def test_list_items_validated():
    gw = Gateway()
    with pytest.raises(GatewayError):
        gw.build("dns", Servers=["1.2.3.4,8.8.8.8"], Names=["naver.com"])
    with pytest.raises(GatewayError):
        gw.build("web", Urls=["http://naver.com/"])  # https만
    with pytest.raises(GatewayError):
        gw.build("web", Urls=["https://naver.com/?q=$(x)"])


def test_build_argv_is_fixed_template():
    argv, _ = Gateway().build("dns", Servers=["1.2.3.4"], Names=["naver.com", "Google.com"])
    assert argv[:6] == ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File"]
    assert argv[6].endswith("dns.ps1")
    assert argv[7:] == ["-Servers", "1.2.3.4", "-Names", "naver.com,google.com"]


def test_run_parses_json_and_audits():
    def fake(argv, timeout):
        return 0, ("\ufeff" + json.dumps({"sent": 50, "received": 50})).encode("utf-8"), b""
    gw = Gateway(runner=fake)
    r = gw.run("ping", Target="192.168.0.1", Count=50)
    assert r.data["received"] == 50
    assert gw.audit[-1]["cmd"] == "ping" and gw.audit[-1]["ok"] is True and gw.audit[-1]["requester"] == "rule"


def test_rejected_command_is_audited():
    gw = Gateway(runner=lambda a, t: (0, b"{}", b""))
    with pytest.raises(GatewayError):
        gw.run("ping", Target="1.1.1.1 & calc")
    assert gw.audit[-1]["ok"] is False


def test_netsh_cp949_decoded():
    gw = Gateway(runner=lambda a, t: (0, "    신호 : 70%".encode("cp949"), b""))
    assert "신호" in gw.run("wlan_interfaces").text
