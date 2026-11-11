"""검사 판정 + 규칙 진단 테스트 (시뮬레이션 원자료, 어느 OS에서나 실행)."""
import pytest

from checks.diagnose import rule_diagnosis
from checks.models import Status
from checks.runner import run_all
from checks.simulate import SCENARIOS
from checks.summary import llm_text

N, W, P = Status.NORMAL, Status.WARNING, Status.PROBLEM


def statuses(sim):
    run = run_all(sim=sim, save=False)
    return {f.id: f.status for f in run.findings}, run


@pytest.mark.parametrize("sid", list(SCENARIOS))
def test_rule_diagnosis_matches_expected(sid):
    _, _, exp = SCENARIOS[sid]
    run = run_all(sim=sid, save=False)
    d = rule_diagnosis(run.findings)
    assert d["root_cause_check"] == exp["root"]
    assert d["prescriptions"] == exp["rx"]
    from prescriptions.catalog import CATALOG
    assert set(d["prescriptions"]) <= set(CATALOG)


def test_f10_normal_has_no_warning_or_problem():
    st, _ = statuses("F10")
    assert all(s == N for s in st.values()), st  # 오탐 0: 정상 PC는 전부 정상


def test_f01_dns_is_problem():  # 1단계 완료 기준: F01 고장 시 C06이 '문제'
    st, run = statuses("F01")
    assert st["C06"] == P
    assert "1.2.3.4" in run.finding("C06").summary and "수동" in run.finding("C06").summary
    assert st["C04"] == N and st["C05"] == N


def test_f02_manual_ip():
    st, _ = statuses("F02")
    assert st["C03"] == W and st["C04"] == P


def test_f03_proxy_vs_direct():
    st, run = statuses("F03")
    assert st["C07"] == P and st["C08"] == P
    assert "직접 연결은 성공" in run.finding("C07").summary
    assert run.finding("C08").metrics["problem_kinds"] == ["proxy"]


def test_f04_hosts_only_naver_fails():
    st, run = statuses("F04")
    assert st["C06"] == N  # DNS 서버 직접 질의는 hosts 영향 없음
    assert run.finding("C07").metrics["failed"] == ["www.naver.com"]
    assert run.finding("C08").metrics["problem_kinds"] == ["hosts"]


def test_f05_adapter_off_cascades():
    st, _ = statuses("F05")
    for cid in ["C01", "C02", "C03", "C04", "C05", "C06", "C07"]:
        assert st[cid] == P, cid


def test_f06_firewall_only_c08():
    st, _ = statuses("F06")
    assert st["C08"] == P
    assert [c for c, s in st.items() if s != N] == ["C08"]


def test_f06_benign_rule_ignored():
    st, run = statuses("F10")  # F10에도 게임 런처 차단 규칙이 1개 있음
    assert st["C08"] == N and run.finding("C08").metrics["outbound_block_rules"] == 1


def test_f07_loss_and_band():
    st, run = statuses("F07")
    assert st["C02"] == W and st["C04"] == P
    assert run.finding("C04").metrics["loss_pct"] == 6.0
    assert run.finding("C02").metrics["band"] == "2.4GHz"


def test_f08_power_save():
    st, _ = statuses("F08")
    assert st["C10"] == W
    assert [c for c, s in st.items() if s != N] == ["C10"]


def test_f09_upstream():
    st, _ = statuses("F09")
    assert st["C04"] == N and st["C05"] == P
    d = rule_diagnosis(run_all(sim="F09", save=False).findings)
    assert d["fixable"] is False and d["consequences"] == ["C06", "C07"]


def test_x01_drops_after_resume():
    st, run = statuses("X01")
    m = run.finding("C09").metrics
    assert st["C09"] == P and m["drops"] == 12 and m["after_resume"] == 12
    assert "절전 해제 직후" in run.finding("C09").summary


def test_c09_excludes_normal_disconnects():
    _, run = statuses("F10")
    m = run.finding("C09").metrics
    assert m["normal_excluded"] == 2 and m["drops"] == 1  # 사용자 끊음·절전은 제외


def test_llm_text_format():
    _, run = statuses("F01")
    lines = llm_text(run.findings).splitlines()
    assert len(lines) == 10
    assert lines[5].startswith("C06 DNS: 문제, 조회 실패")


def test_replay_reproduces_sim(tmp_path):
    a = run_all(sim="F07", runs_dir=tmp_path)
    b = run_all(replay=a.raw_dir, save=False)
    assert [f.to_dict() | {"raw_ref": "", "duration_ms": 0} for f in a.findings] == \
           [f.to_dict() | {"raw_ref": "", "duration_ms": 0} for f in b.findings]
    assert (tmp_path / a.run_id / "C04.json").exists()
    assert a.finding("C04").raw_ref == f"{a.run_id}/C04.json"


def test_collect_error_becomes_error_status():
    from checks import c10_power
    from checks.runner import _judge
    f = _judge(c10_power, {"collect_error": "boom"})
    assert f.status == Status.ERROR


def test_c03_null_dns_while_disconnecting():
    """실제 사례: 와이파이가 끊기는 순간 DNS 목록이 [null] → 판정 오류(TypeError)였음."""
    import json
    from pathlib import Path

    from checks import c03_ip
    raw = json.loads((Path(__file__).parent / "fixtures" / "real_disconnecting" / "C03.json").read_text(encoding="utf-8"))
    f = c03_ip.judge(raw)
    assert f.status != Status.ERROR and f.metrics["dns_servers"] == [] and f.metrics["gateway"] is None


def test_live_run_prefetches_slow_commands_alongside_context():
    """끊김 기록(wlanlog)·설정(settings)은 기준 정보가 필요 없어 context와 동시에 시작한다 (진단 시간 단축)."""
    import threading
    import time as _t
    from checks.runner import run_all
    from checks.simulate import scenario
    from gateway.readonly import CmdResult

    ctx, raws = scenario("F10")
    started: dict[str, float] = {}
    calls: list[str] = []
    lock = threading.Lock()

    class FakeGW:
        audit: list = []

        def run(self, cmd_id, requester="rule", approved=False, chosen_by="", **args):
            with lock:
                calls.append(cmd_id)
                started.setdefault(cmd_id, _t.perf_counter())
            if cmd_id == "context":
                _t.sleep(0.3)
                return CmdResult(cmd_id, 0, "", "", 300, ctx)
            _t.sleep(0.05)
            return CmdResult(cmd_id, 0, "", "", 50, {})

    t0 = _t.perf_counter()
    run_all(gateway=FakeGW(), save=False)
    assert calls.count("wlanlog") == 1 and calls.count("settings") == 1
    assert started["wlanlog"] - t0 < 0.2 and started["settings"] - t0 < 0.2   # context(0.3초)가 끝나기 전에 시작


def test_c09_only_judges_current_wifi():
    """학교 와이파이 기록은 참고만, 지금 연결된 와이파이(마지막 연결 SSID)의 끊김만 판정."""
    from checks import c09_drops as c09
    base = "2026-11-06T10:00:00"
    def ev(sec, eid, ssid, reason=""):
        from datetime import datetime, timedelta
        t = (datetime.fromisoformat(base) + timedelta(seconds=sec)).isoformat()
        return {"t": t, "id": eid, "ssid": ssid, "reason": reason}
    raw = {"days": 3, "power": [], "wlan": [
        ev(0, 8001, "School"), ev(100, 8003, "School", "network lost"),
        ev(200, 8001, "School"), ev(300, 8003, "School", "network lost"),
        ev(400, 8001, "School"), ev(500, 8003, "School", "network lost"),
        ev(600, 8001, "Home"),
        ev(1000, 8003, "Home", "network lost"),
    ]}
    f = c09.judge(raw)
    assert f.metrics["drops"] == 1 and f.metrics["other_abnormal"] == 3
    assert f.metrics["current_ssid"] == "Home"
    assert f.status.name == "NORMAL"  # 1회는 정상 범위


def test_c09_ignores_future_dated_events_real_pc():
    """실제 PC(11/7): F16(시계 +400일) 검증 때 남은 2027-12-11 학교 연결 기록이 '가장 최근 연결'로 잡혀
    집에서 학교 기준 끊김 24회 → '잦은 끊김'. 미래 기록을 버리면 집 기준 3회(정상)."""
    import json
    from pathlib import Path
    from checks import c09_drops
    raw = json.loads((Path(__file__).parent / "fixtures" / "real_future_clock" / "C09.json").read_text(encoding="utf-8"))
    f = c09_drops.judge(raw)
    assert f.metrics["current_ssid"] == "HOME_5G" and f.metrics["future_ignored"] == 1
    assert f.status.name == "NORMAL" and f.metrics["abnormal"] == 3 and f.metrics["other_abnormal"] == 29


def test_c08_ping_only_firewall_rule_is_not_web_block():
    """실제 PC(11/8) F27: 나가는 ping(ICMPv4)만 막는 규칙을 '모든 프로그램의 웹 연결 차단'(문제)으로 적어
    AI가 '웹이 막혔다'고 잘못 설명함 → 'ping만 막음, 웹은 영향 없음'(주의)으로"""
    import json
    from pathlib import Path
    from checks.c08_settings import check_firewall
    fw = json.loads((Path(__file__).parent / "fixtures" / "real_ping_block" / "C08_firewall.json")
                    .read_text(encoding="utf-8"))["firewall"]
    items = check_firewall(fw)
    assert [(lv, k) for lv, k, *_ in items] == [("warning", "firewall_ping")]
    assert "ping(ICMP)만" in items[0][2] and "웹 연결에는 영향 없고" in items[0][2]
    web = dict(fw, outbound_block_rules=[fw["outbound_block_rules"][0] | {"protocol": "TCP", "remote_port": "443"}])
    assert [k for _, k, *_ in check_firewall(web)] == ["firewall"]


def test_c04_uses_gateway_ping_started_early():
    """게이트웨이 ping은 기준 정보를 기다리지 않고 미리 시작 (ping_gw). 주소가 기준 정보와 같으면 그대로 쓰고,
    다르면(VPN 등) 기준 정보의 게이트웨이로 다시 잰다"""
    from checks import c04_gateway as c04
    from gateway.readonly import CmdResult

    class Env:
        def __init__(self, early):
            self.early, self.calls = early, []

        def take(self, cmd_id, **args):
            assert cmd_id == "ping_gw" and args["AutoGateway"] == 1
            return CmdResult(cmd_id, 0, "", "", 1, self.early)

        def cmd(self, cmd_id, **args):
            self.calls.append((cmd_id, args.get("Target")))
            return CmdResult(cmd_id, 0, "", "", 1, {"target": args["Target"], "sent": 50, "received": 50, "rtts": [1] * 50})

    ctx = {"ip": {"gateways": ["192.168.0.1"]}}
    e = Env({"target": "192.168.0.1", "sent": 50, "received": 49, "rtts": [2] * 49})
    raw = c04.collect(e, ctx)
    assert raw["early"] and raw["ping"]["received"] == 49 and e.calls == []
    e = Env({"target": "10.8.0.1", "sent": 50, "received": 50, "rtts": [2] * 50})
    raw = c04.collect(e, ctx)
    assert e.calls == [("ping", "192.168.0.1")] and raw["ping"]["target"] == "192.168.0.1"


# ---------------------------------------------------------------- 채널 혼잡 (주변 공유기 목록으로)
def _crowd_fixture(name):
    import json
    from pathlib import Path
    return json.loads((Path(__file__).parent / "fixtures" / "real_crowd" / name).read_text(encoding="utf-8"))


def test_channel_crowd_real_school():
    """학교 실제 PC 11/9 14:00 (5GHz 161): 같은 80MHz 묶음(149~161)을 쓰는 다른 공유기 5대 → 붐빔.
    내 공유기가 이름만 바꿔 내보내는 AYU_Guest(44:1e:98:08:c4:fc)는 세지 않음"""
    from checks.c02_wifi import channel_crowd, crowd_text
    b = _crowd_fixture("school_5g.json")
    cc = channel_crowd(b, "44:1e:98:48:c4:fc", "5GHz", 161)
    assert cc["level"] == "busy" and cc["strong"] == 5 and "halinux5G" in cc["names"]
    assert "AYU_Guest" not in cc["names"]
    assert crowd_text(cc).startswith("지금 채널(5GHz 161)을 주변 공유기 5대가 같이 써요")


def test_channel_crowd_groups_names_of_one_radio():
    """KT 실제 PC 11/11: 16:e6:6b:01:99:cc(KT_WiFi_7_99C6)와 1a:e6:6b:01:99:cc(이름 숨김)는 한 공유기 → 1대"""
    from checks.c02_wifi import channel_crowd, same_radio
    assert same_radio("16:e6:6b:01:99:cc", "1a:e6:6b:01:99:cc") and same_radio("44:1e:98:48:c4:fc", "44:1e:98:08:c4:fc")
    assert not same_radio("44:1e:98:48:c4:fc", "44:1e:98:48:b5:5c")
    cc = channel_crowd(_crowd_fixture("kt_home.json"), "60:29:d5:3a:74:34", "5GHz", 36)
    assert cc["strong"] == 1 and cc["level"] == "some"


def test_channel_crowd_24ghz_overlap_and_best_channel():
    """2.4GHz는 ±4채널이 겹침 (1·6·11만 안 겹침). 붐비면 덜 붐비는 채널을 권함"""
    from checks.c02_wifi import channel_crowd
    def e(mac, ch, q, ssid="x"):
        return {"ssid": ssid, "bssid": mac, "quality": q, "freq_khz": (2407 + 5 * ch) * 1000, "type": 1}
    bss = [e("00:00:00:00:00:01", 6, 90, "me"),
           e("10:11:12:13:00:01", 4, 70), e("20:21:22:23:00:01", 7, 60), e("30:31:32:33:00:01", 9, 55),
           e("40:41:42:43:00:01", 6, 45), e("50:51:52:53:00:01", 11, 30), e("60:61:62:63:00:01", 1, 20)]
    cc = channel_crowd({"ok": True, "scanned": True, "bss": bss}, "00:00:00:00:00:01", "2.4GHz", 6)
    assert cc["level"] == "busy" and cc["strong"] == 4 and cc["best"]["channel"] == 1 and cc["best"]["strong"] == 1   # 채널 4와만 겹침
    # 기억해 둔 목록이 너무 짧으면 판단하지 않음 ('한산'이라고 잘못 말하지 않게)
    assert channel_crowd({"ok": True, "scanned": False, "bss": bss[:2]}, "00:00:00:00:00:01", "2.4GHz", 6) is None
