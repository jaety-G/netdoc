"""처방 엔진: 백업→적용→확인→되돌림, 순서·생략, 신고서·안내, 쓰기 게이트웨이, API 승인."""
import json

import pytest

from checks.diagnose import rule_diagnosis
from checks.runner import run_all
from checks.simulate import scenario
from gateway import Gateway, GatewayError
from prescriptions.catalog import applicable
from prescriptions.engine import SimBackend, apply_args, execute, restore_args


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    import netdoc_paths
    monkeypatch.setattr(netdoc_paths, "DATA", tmp_path)
    monkeypatch.setattr(netdoc_paths, "RUNS_DIR", tmp_path / "runs")


def go(sid, rx, backend=None):
    run = run_all(sim=sid, save=False)
    d = rule_diagnosis(run.findings)
    events = []
    out = execute(rx, run_id="r1", findings=run.findings, final=d | {"rule": d},
                  backend=backend or SimBackend(sid, delay=0), emit=lambda k, v: events.append((k, v)))
    return out, events


def status(out):
    return [(s["rx"], s["status"]) for s in out["steps"]]


def test_f01_flush_no_effect_then_dns_auto_fixes():
    out, ev = go("F01", ["P02", "P01"])
    assert status(out) == [("P02", "no_effect"), ("P01", "fixed")]
    assert out["compare"]["after"]["title"] == "이상 없음" and out["compare"]["resolved"]
    kinds = [k for k, _ in ev]
    assert kinds[0] == "apply_start" and "recheck_start" in kinds and kinds.count("check") == 10


def test_f07_wrong_first_is_rolled_back():
    out, _ = go("F07", ["P10", "P09"])
    assert status(out) == [("P10", "rolled_back"), ("P09", "fixed")]


def test_after_fix_rest_skipped():
    out, _ = go("F07", ["P09", "P10"])
    assert status(out) == [("P09", "fixed"), ("P10", "skipped")]


def test_report_and_guide_run_last_without_changes():
    out, ev = go("F09", ["P13"])
    assert out["compare"]["rechecked"] is False and "recheck_start" not in [k for k, _ in ev]
    s = out["steps"][0]
    assert s["status"] == "report" and "공유기 너머" in s["text"] and s["path"].endswith(".txt")
    out, _ = go("F06", ["P12"])
    assert out["steps"][0]["status"] == "guide" and "NetDoc F06 test block" in out["steps"][0]["text"]


def test_not_applicable_is_skipped():
    out, _ = go("F01", ["P04"])            # IP는 자동 → P04는 의미 없음
    assert status(out) == [("P04", "skipped")] and "자동" in out["steps"][0]["message"]


def test_args_from_findings():
    ctx, _ = scenario("F04")
    f = {x.id: x for x in run_all(sim="F04", save=False).findings}
    assert apply_args("P11", ctx, f) == {"Lines": [23, 24], "Domains": ["naver.com"]}
    assert restore_args("P01", ctx, {"servers": ["1.2.3.4"]}) == {"Index": 12, "Servers": ["1.2.3.4"]}
    assert restore_args("P10", ctx, {"value": "0"}) == {"Index": 12, "Keyword": "MIMOPowerSaveMode", "Value": "0"}


class FakeLive:
    """LiveBackend 흉내: 게이트웨이 호출을 기록하고, 확인 검사는 정해진 결과를 돌려준다."""
    is_admin = True

    def __init__(self, sid, fixes, fail_apply=False):
        self.sid, self.fixes, self.fail_apply = sid, fixes, fail_apply
        self.ctx, _ = scenario(sid)
        self.calls, self.audit, self.last = [], [], None

    def call(self, rx, action, args, chosen_by):
        self.calls.append((rx, action, args))
        if action == "backup":
            return {"ok": True, "data": {"servers": ["1.2.3.4"]}}
        if action == "apply":
            self.last = rx
            return {"ok": not self.fail_apply, "error": "Access denied" if self.fail_apply else ""}
        return {"ok": True}

    def verify(self, checks):
        sid = "F10" if self.last in self.fixes else self.sid
        return {f.id: f for f in run_all(sim=sid, only=checks, save=False).findings}

    def recheck(self, progress):
        return run_all(sim="F10" if self.last in self.fixes else self.sid, save=False, progress=progress)


def test_live_flow_backup_apply_restore(monkeypatch):
    monkeypatch.setattr("prescriptions.engine.time.sleep", lambda s: None)
    b = FakeLive("F01", fixes=set())
    out, _ = go("F01", ["P01"], backend=b)
    assert [c[:2] for c in b.calls] == [("P01", "backup"), ("P01", "apply"), ("P01", "restore")]
    assert b.calls[2][2] == {"Index": 12, "Servers": ["1.2.3.4"]}        # 백업값으로 되돌림
    assert out["steps"][0]["status"] == "rolled_back" and len(out["steps"][0]["verify"]) == 2   # 대기 후 재확인


def test_apply_error_restores(monkeypatch):
    monkeypatch.setattr("prescriptions.engine.time.sleep", lambda s: None)
    b = FakeLive("F01", fixes={"P01"}, fail_apply=True)
    out, _ = go("F01", ["P01"], backend=b)
    assert out["steps"][0]["status"] == "rolled_back" and "Access denied" in out["steps"][0]["message"]


def test_non_admin_refused():
    b = FakeLive("F01", fixes={"P01"})
    b.is_admin = False
    out, _ = go("F01", ["P01"], backend=b)
    assert out["steps"][0]["status"] == "failed" and "관리자" in out["steps"][0]["message"] and b.calls == []


# ---------------------------------------------------------- 쓰기 게이트웨이
def test_write_requires_approval():
    gw = Gateway(runner=lambda a, t: (0, b'{"ok": true}', b""))
    with pytest.raises(GatewayError):
        gw.run("rx_P02", Action="apply")
    r = gw.run("rx_P02", requester="user", approved=True, chosen_by="ai", Action="apply")
    assert r.data["ok"] and gw.audit[-1]["kind"] == "write" and gw.audit[-1]["approved"] is True
    assert gw.audit[-1]["chosen_by"] == "ai"


@pytest.mark.parametrize("cmd,args", [
    ("rx_P06", {"Action": "apply", "Name": 'Wi-Fi" & calc'}),
    ("rx_P06", {"Action": "apply", "Name": "Wi-Fi", "WifiProfile": "a;b"}),
    ("rx_P11", {"Action": "restore", "BackupFile": r"C:\Windows\System32\drivers\etc\hosts"}),
    ("rx_P11", {"Action": "restore", "BackupFile": r"C:\Temp\hosts.netdoc-20261105-101010.bak"}),
    ("rx_P05", {"Action": "restore", "Pac": "javascript:alert(1)"}),
    ("rx_adv", {"Action": "apply", "Index": 1, "Keyword": "WakeOnMagicPacket"}),
    ("rx_P01", {"Action": "delete", "Index": 1}),
    ("rx_P08", {"Action": "restore", "Ac": 9}),
])
def test_write_args_rejected(cmd, args):
    with pytest.raises(GatewayError):
        Gateway().build(cmd, **args)


def test_write_argv_paths():
    argv, _ = Gateway().build("rx_P11", Action="restore",
                              BackupFile=r"C:\Windows\System32\drivers\etc\hosts.netdoc-20261105-101010.bak")
    assert argv[6].replace("\\", "/").endswith("prescriptions/ps/P11_hosts_disable.ps1")


def test_applicable_rules():
    f = {x.id: x for x in run_all(sim="F10", save=False).findings}
    assert applicable("P01", f)[0] is False and applicable("P08", f)[0] is False and applicable("P02", f)[0] is True


# ---------------------------------------------------------- API
def test_api_apply_flow(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from server.main import create_app
    from storage import Store
    from tests.fakes import FakeLLM
    monkeypatch.setattr("server.orchestrator.SIM_DELAY_SEC", 0)
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    app = create_app(store=Store(tmp_path / "t.db"), llm=FakeLLM(), runs_dir=tmp_path / "runs", warmup=False)
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    H = {"X-NetDoc": "1"}

    def events(job):
        out, et = [], None
        with c.stream("GET", f"/api/jobs/{job}/events") as r:
            for line in r.iter_lines():
                if line.startswith("event: "):
                    et = line[7:]
                elif line.startswith("data: "):
                    out.append((et, json.loads(line[6:])["data"]))
        return out

    job = c.post("/api/diagnose", json={"mode": "sim", "sim": "F01"}, headers=H).json()["job_id"]
    run_id = events(job)[-1][1]["run_id"]
    assert c.post(f"/api/runs/{run_id}/apply", json={"rx": ["P07"]}, headers=H).status_code == 400   # 제안 밖
    assert c.post(f"/api/runs/{run_id}/apply", json={"rx": ["P01"]}).status_code == 403             # 헤더 없음
    r = c.post(f"/api/runs/{run_id}/apply", json={"rx": ["P02", "P01"]}, headers=H)
    assert r.status_code == 200
    ev = events(r.json()["job_id"])
    done = ev[-1][1]
    assert done["kind"] == "apply" and done["compare"]["after"]["title"] == "이상 없음"
    assert [s["status"] for s in done["steps"]] == ["no_effect", "fixed"]
    assert c.post(f"/api/runs/{run_id}/apply", json={"rx": ["P01"]}, headers=H).status_code == 400  # 두 번 적용
    audit = c.get(f"/api/runs/{run_id}/audit").json()
    writes = [a for a in audit if a["kind"] == "write"]
    assert writes and all(a["approved"] == 1 for a in writes)
    assert any(a["args"].get("chosen_by") == "ai" for a in writes)


def test_real_eval_f05_ai_p06_falls_back_to_rule_p07():
    """실제 검증(2026-11-06) F05: AI가 꺼진 어댑터에 P06(재연결)을 골라 수리 실패 → P06 제거, 규칙 P07 사용."""
    from ai.netdoc import validate
    from server.orchestrator import merge
    run = run_all(sim="F05", save=False)
    ai_out = {"status": "문제", "title": "와이파이가 켜지지 않음", "root_cause_check": "C01", "cause": "x",
              "evidence": ["C01"], "consequences": [], "fixable": True, "prescriptions": ["P06"], "explain": "x"}
    res, warns = validate(ai_out, run.findings)
    assert res["prescriptions"] == [] and any("어댑터" in w for w in warns)
    final = merge(rule_diagnosis(run.findings), {"ok": True, "result": res, "warnings": warns})
    assert final["prescriptions"] == ["P07"] and final["prescriptions_source"] == "rule" and final["ai"] is not None


def test_dns_answer_without_a_record_counts_as_working():
    """실제 검증: anyang.ac.kr은 A 레코드 없이 답이 와서 평소에도 '주의'가 떴고 AI를 헷갈리게 했음."""
    from checks import c06_dns
    names = ["naver.com", "google.com", "anyang.ac.kr"]
    raw = {"servers": ["168.126.63.1"], "mode": "auto", "names": names,
           "results": [{"name": n, "server": "168.126.63.1", "ok": n != "anyang.ac.kr", "ms": 20, "error": ""}
                       for n in names]}
    assert c06_dns.judge(raw).status.value == "normal"


@pytest.mark.parametrize("sid", ["F01", "F02", "F03", "F04", "F05", "F07", "F08", "X02", "F11", "F12", "F13", "F14",
                                 "F15", "F16", "F18", "F19", "F20", "F21", "F22", "F23", "X04"])
def test_every_fixable_fault_is_repaired_by_rule_prescriptions(sid):
    """규칙이 고른 처방을 차례로 적용하면(시뮬레이션) 재진단에서 해결된다."""
    run = run_all(sim=sid, save=False)
    d = rule_diagnosis(run.findings)
    out, _ = go(sid, d["prescriptions"])
    assert out["compare"]["resolved"], [(s["rx"], s["status"], s["message"]) for s in out["steps"]]


def test_enabler_does_not_stop_followup():
    out, _ = go("F11", ["P14", "P06"])
    assert out["steps"][0]["status"] == "enabled"
    assert out["steps"][1]["status"] in ("fixed", "skipped")


def test_network_reset_is_reboot_and_irreversible():
    class B(FakeLive):
        pass
    b = B("F01", fixes=set())
    run = run_all(sim="F01", save=False)
    out = execute(["P22"], run_id="r", findings=run.findings, final={"rule": {}}, backend=b, emit=lambda k, v: None)
    assert out["steps"][0]["status"] == "reboot" and [c[1] for c in b.calls] == ["apply"]


def test_new_write_args_from_findings():
    ctx, _ = scenario("F19")
    f = {x.id: x for x in run_all(sim="F19", save=False).findings}
    assert apply_args("P20", ctx, f) == {"Routes": ["0.0.0.0/1_192.168.0.253_12", "128.0.0.0/1_192.168.0.253_12"]}
    f = {x.id: x for x in run_all(sim="F23", save=False).findings}
    assert apply_args("P05", ctx, f) == {"Targets": ["env"]}
    f = {x.id: x for x in run_all(sim="F12", save=False).findings}
    assert apply_args("P15", ctx, f) == {"Services": ["WlanSvc"]}
    assert restore_args("P21", ctx, {"mtu": 1280}) == {"Index": 12, "Mtu": 1280}


def test_ai_disagreeing_root_uses_rule_prescriptions():
    """실제 검증 F08: AI가 C06(DNS)을 원인으로 보고 P02를 골랐음 → 규칙(C10, P08)을 따른다."""
    from server.orchestrator import merge
    run = run_all(sim="F08", save=False)
    rule = rule_diagnosis(run.findings)
    ai = {"ok": True, "warnings": [], "result": {"status": "주의", "title": "DNS 조회 불안정", "root_cause_check": "C06",
                                                 "cause": "x", "evidence": ["C06"], "consequences": [], "fixable": True,
                                                 "prescriptions": ["P02"], "explain": "x"}}
    final = merge(rule, ai)
    assert final["prescriptions"] == ["P08"] and final["prescriptions_source"] == "rule"
    assert final["ai_prescriptions"] == ["P02"] and final["ai"]["agree_root"] is False


def test_ai_agreeing_but_missing_rule_fix_gets_it_appended():
    """실제 검증 2차 F01: AI가 원인(C06)은 맞혔지만 P02만 골라 수리 실패 → 규칙의 P01을 뒤에 붙인다."""
    from server.orchestrator import merge
    run = run_all(sim="F01", save=False)
    rule = rule_diagnosis(run.findings)
    ai = {"ok": True, "warnings": [], "result": {"status": "문제", "title": "수동 DNS 설정 오류", "root_cause_check": "C06",
                                                 "cause": "x", "evidence": ["C06"], "consequences": ["C07"],
                                                 "fixable": True, "prescriptions": ["P02"], "explain": "x"}}
    assert merge(rule, ai)["prescriptions"] == ["P02", "P01"]


@pytest.mark.parametrize("sid,root,rx", [("F20", "C03", ["P21"]), ("F19", "C08", ["P20"])])
def test_real_eval_config_warning_beats_drop_history(sid, root, rx):
    """실제 검증 2차 F19·F20: 학교 망의 끊김 기록(C09 문제) 때문에 규칙이 '잦은 끊김'을 원인으로 골랐음.
    지금 고칠 수 있는 설정 이상(수동 경로, MTU)이 과거 기록보다 먼저다."""
    import dataclasses
    from checks.models import Status
    run = run_all(sim=sid, save=False)
    fs = [dataclasses.replace(f, status=Status.PROBLEM, metrics=f.metrics | {"days": 3, "abnormal": 14})
          if f.id == "C09" else f for f in run.findings]
    d = rule_diagnosis(fs)
    assert d["root_cause_check"] == root and d["prescriptions"] == rx


def test_p07_not_applicable_when_adapter_is_fine():
    """실제 검증 2차 F12: AI가 WLAN 서비스 꺼짐에 P07(어댑터 재시작)을 먼저 골라 45초 낭비."""
    ok, why = applicable("P07", {f.id: f for f in run_all(sim="F12", save=False).findings})
    assert not ok and "어댑터" in why
    assert applicable("P07", {f.id: f for f in run_all(sim="F05", save=False).findings})[0]


def test_drop_history_not_compared_when_clock_was_wrong():
    """실제 재검증 F16: 시계가 400일 빠를 때는 끊김 기록이 0회로 읽혀, 시계를 고친 뒤 '나빠짐'으로 잘못 셌음."""
    import dataclasses
    from checks.models import Status
    from prescriptions.engine import compare
    before = run_all(sim="F16", save=False).findings
    after = [dataclasses.replace(f, status=Status.PROBLEM) if f.id == "C09" else
             dataclasses.replace(f, status=Status.NORMAL, metrics={}) if f.id == "C07" else f for f in before]
    c = compare(before, after)
    assert c["worse"] == 0 and next(r for r in c["rows"] if r["id"] == "C09")["change"] == "unknown"


def test_real_settings_app_dns_is_manual_and_gets_p01():
    """실제 사례(2026-11-06 09:08): Windows 11 설정 앱에서 와이파이 DNS를 192.193.194.195로 수동 지정.
    설정 앱은 어댑터의 NameServer가 아니라 와이파이별 ProfileNameServer에 저장해서 '자동'으로 잘못 보고,
    P02(DNS 기억 지우기)만 처방 → 안 고쳐짐."""
    from pathlib import Path
    fs = run_all(replay=Path(__file__).parent / "fixtures" / "real_settings_dns", save=False).findings
    f = {x.id: x for x in fs}
    assert f["C06"].metrics["mode"] == "manual" and "수동" in f["C06"].summary
    d = rule_diagnosis(fs)
    assert d["root_cause_check"] == "C06" and "P01" in d["prescriptions"]
    assert applicable("P01", f)[0]


@pytest.mark.parametrize("ip,src", [
    ({"dns_static": "1.2.3.4", "dns_servers": ["1.2.3.4"], "dns_dhcp": "8.8.8.8", "dhcp": "Enabled"}, "adapter"),
    ({"dns_static": "", "dns_profile": "192.193.194.195", "dns_servers": ["192.193.194.195"],
      "dns_dhcp": "168.126.63.1 8.8.8.8", "dhcp": "Enabled"}, "network"),
    ({"dns_static": "", "dns_servers": ["192.193.194.195"], "dns_dhcp": "168.126.63.1 8.8.8.8", "dhcp": "Enabled"}, "unknown"),
    ({"dns_static": "", "dns_servers": ["168.126.63.1", "8.8.8.8"], "dns_dhcp": "168.126.63.1 8.8.8.8", "dhcp": "Enabled"}, ""),
    ({"dns_static": "", "dns_servers": ["10.0.0.1"], "dns_dhcp": "", "dhcp": "Enabled"}, ""),
])
def test_dns_source(ip, src):
    from checks.c03_ip import dns_source
    assert dns_source(ip) == src


def test_p01_restore_uses_backup_file():
    ctx = {"adapter": {"index": 12}}
    f = r"C:\ProgramData\NetDoc\backup\P01-20261106-091000.json"
    assert restore_args("P01", ctx, {"backup_file": f, "servers": ["1.2.3.4"]}) == {"Index": 12, "BackupFile": f}


def test_ps_params_not_overwritten_by_same_name_variable():
    """PowerShell 변수 이름은 대소문자를 가리지 않는다: dns.ps1의 `$control = $null`이 -Control 인자를 지워
    대조 DNS(1.1.1.1) 질의가 한 번도 실행되지 않았음."""
    import re
    from pathlib import Path
    root = Path(__file__).parent.parent
    bad = []
    for f in [*root.glob("checks/ps/*.ps1"), *root.glob("prescriptions/ps/*.ps1"), *root.glob("eval/faults/*.ps1")]:
        s = f.read_text(encoding="utf-8")
        m = re.search(r"param\((.*?)\n\)", s, re.S)
        if not m:
            continue
        body = s[m.end():]
        for p in re.findall(r"\]\s*\$(\w+)", m.group(1)):
            if re.search(r"\$%s\s*\+?=(?!=)" % p, body, re.I) or re.search(r"foreach\s*\(\s*\$%s\s+in" % p, body, re.I):
                bad.append(f"{f.name}: ${p}")
    assert not bad, bad


def test_p01_gateway_accepts_backup_file_and_rejects_other_paths():
    ok = r"C:\ProgramData\NetDoc\backup\P01-20261106-091000.json"
    argv, _ = Gateway().build("rx_P01", Action="restore", Index=12, BackupFile=ok)
    assert ok in argv
    with pytest.raises(GatewayError):
        Gateway().build("rx_P01", Action="restore", Index=12, BackupFile=r"C:\Windows\evil.json")


def test_real_eval_f24_small_gateway_loss_does_not_hide_dead_dns():
    """실제 검증(10:16) F24: 와이파이 재연결 직후 게이트웨이 손실 4%(C04 문제) 때문에 규칙이 '무선 구간 손실'(P10)을 골랐음.
    DNS가 전부 실패하는 것은 4% 손실로 설명되지 않는다."""
    import dataclasses
    from checks.models import Status
    fs = run_all(sim="F24", save=False).findings
    fs = [dataclasses.replace(f, status=Status.PROBLEM, metrics=f.metrics | {"sent": 50, "received": 48, "loss_pct": 4.0})
          if f.id == "C04" else
          dataclasses.replace(f, status=Status.WARNING, metrics=f.metrics | {"sent": 50, "received": 49, "loss_pct": 2.0})
          if f.id == "C05" else f for f in fs]
    d = rule_diagnosis(fs)
    assert d["root_cause_check"] == "C06" and d["prescriptions"] == ["P01"]


def test_heavy_loss_but_public_dns_answers_points_to_dns_setting():
    """실제 검증(10:55) F24: 학교 망 손실 34% 중 수동 DNS 고장 → 규칙이 무선 손실(P10)을 골랐음.
    같은 순간 공용 DNS 대조 질의가 성공했으면 원인은 DNS 설정이다."""
    import dataclasses
    from checks.models import Status
    fs = run_all(sim="F24", save=False).findings
    fs = [dataclasses.replace(f, status=Status.PROBLEM, metrics=f.metrics | {"sent": 50, "received": 33, "loss_pct": 34.0})
          if f.id in ("C04", "C05") else
          dataclasses.replace(f, metrics=f.metrics | {"control_ok": True}) if f.id == "C06" else f for f in fs]
    d = rule_diagnosis(fs)
    assert d["root_cause_check"] == "C06" and d["prescriptions"] == ["P01"]


def test_prescription_scripts_share_common_helpers():
    """처방 스크립트는 결과 출력·백업 함수를 _common.ps1에서 가져온다 (같은 코드 19벌 복사 제거)."""
    from pathlib import Path
    from gateway.write import WRITE_CATALOG
    d = Path(__file__).parent.parent / "prescriptions" / "ps"
    common = (d / "_common.ps1").read_text(encoding="utf-8")
    assert all(f"function {n}" in common for n in ("Done", "New-BackupFile", "Read-BackupFile"))
    for script in {s.script for s in WRITE_CATALOG.values()}:
        s = (d / script).read_text(encoding="utf-8")
        assert ". (Join-Path $PSScriptRoot '_common.ps1')" in s, script
        assert not any(f"function {n}" in s for n in ("Done", "New-BackupFile", "Read-BackupFile")), script
        assert s.isascii(), script


def test_workaround_goes_after_real_fix():
    """실제 검증(15:18) F24: AI가 P19(공용 DNS 임시 변경)만 골라 P19로 '해결' → 수동 DNS는 그대로 남음."""
    from server.orchestrator import merge
    rule = rule_diagnosis(run_all(sim="F24", save=False).findings)
    ai = {"ok": True, "result": rule | {"prescriptions": ["P19"], "explain": "x"}}
    assert merge(rule, ai)["prescriptions"] == ["P01", "P19"]


def test_real_eval3_f10_ai_other_root_is_not_auto_applied():
    """실제 검증 3차(20:12) F10 정상 PC: 규칙은 처방 없음, AI는 느린 DNS(C06 주의)를 원인으로 P22(초기화)를 골라
    그대로 적용됐음. 원인이 다르면 AI 처방은 고르지 않고 보여주기만, P22는 '문제'가 있을 때만."""
    import dataclasses
    from checks.models import Status
    from server.orchestrator import merge
    fs = run_all(sim="F10", save=False).findings
    fs = [dataclasses.replace(f, status=Status.WARNING) if f.id == "C06" else f for f in fs]
    f = {x.id: x for x in fs}
    assert not applicable("P22", f)[0]
    rule = rule_diagnosis(fs)
    other = "C07" if rule["root_cause_check"] != "C07" else "C05"
    ai = {"ok": True, "result": rule | {"root_cause_check": other, "prescriptions": ["P22"], "explain": "x"}}
    m = merge(rule, ai)
    assert m["prescriptions"] == rule["prescriptions"] and m["ai_prescriptions"] == ["P22"]


# ---------------------------------------------------------------- P24 더 좋은 공유기(BSSID)로 옮기기
def _bss(cur_bssid, cur_q, entries, ssid="AY_WiFi"):
    from checks.simulate import bss_entry, bss_state
    return bss_state({"ssid": ssid, "bssid": cur_bssid, "profile": ssid, "quality": cur_q, "state": 1},
                     [bss_entry(b, q, f, ssid=s or ssid) for b, q, f, s in entries])


def test_p24_candidate_rules():
    from checks.c02_wifi import analyze_bss
    cur = "aa:aa:aa:aa:aa:01"
    # 같은 5GHz에서 신호 45 → 80: 옮긴다 (45%는 50% 미만이라 5GHz 가산점 없음 → 90 - 45)
    r = analyze_bss(_bss(cur, 45, [(cur, 45, 5180, None), ("aa:aa:aa:aa:aa:02", 80, 5745, None)]), "AY_WiFi", cur, 45, "5GHz")
    assert r["better_bss"]["bssid"] == "aa:aa:aa:aa:aa:02" and r["better_bss"]["gain"] == 45 and r["bss_same"] == 2
    # 10 차이(65 → 55+10)는 끊김만 생겨서 안 옮긴다
    r = analyze_bss(_bss(cur, 55, [(cur, 55, 5180, None), ("aa:aa:aa:aa:aa:02", 65, 5745, None)]), "AY_WiFi", cur, 55, "5GHz")
    assert "better_bss" not in r
    # 2.4GHz 55% → 같은 공유기의 5GHz 65%: 대역 가산점(+10)으로 20 차이 → 옮긴다
    r = analyze_bss(_bss(cur, 55, [(cur, 55, 2437, None), ("aa:aa:aa:aa:aa:02", 65, 5745, None)]), "AY_WiFi", cur, 55, "2.4GHz")
    assert r["better_bss"]["band"] == "5GHz" and r["better_bss"]["channel"] == 149
    # 이름이 다른 와이파이는 아무리 세도 후보가 아님 (비밀번호·망이 다름)
    r = analyze_bss(_bss(cur, 30, [(cur, 30, 5180, None), ("bb:bb:bb:bb:bb:01", 99, 5745, "Neighbor")]), "AY_WiFi", cur, 30, "5GHz")
    assert "better_bss" not in r and r["bss_same"] == 1
    # 후보 신호가 60% 미만이면 옮기지 않음
    r = analyze_bss(_bss(cur, 20, [(cur, 20, 2437, None), ("aa:aa:aa:aa:aa:02", 55, 2462, None)]), "AY_WiFi", cur, 20, "2.4GHz")
    assert "better_bss" not in r


def test_p24_location_permission_error_is_not_fatal():
    """Windows 11 24H2 위치 권한 꺼짐 → 공유기 목록 API 액세스 거부. 와이파이 판정은 그대로."""
    from checks.c02_wifi import analyze_bss
    r = analyze_bss({"ok": False, "errors": ["bss: Access is denied. WlanGetNetworkBssList failed (5)"]}, "x", "a", 50, "5GHz")
    assert r["bss_location"] is True and "better_bss" not in r


def test_p24_diagnosis_puts_move_first_on_wireless_loss():
    import dataclasses
    run = run_all(sim="F25", save=False)
    d = rule_diagnosis(run.findings)
    assert d["root_cause_check"] == "C02" and d["prescriptions"] == ["P24"] and d["fixable"]
    # 무선 손실(C04 주의)과 겹치면 P24가 MIMO 절전보다 먼저
    fs = run_all(sim="F07", save=False).findings
    c2 = next(f for f in run.findings if f.id == "C02")
    fs = [dataclasses.replace(f, metrics=f.metrics | {"better_bss": c2.metrics["better_bss"]}) if f.id == "C02" else f
          for f in fs]
    d = rule_diagnosis(fs)
    assert d["root_cause_check"] == "C04" and d["prescriptions"][0] == "P24" and len(d["prescriptions"]) <= 3


def test_p24_not_applicable_without_better_ap():
    fs = {f.id: f for f in run_all(sim="F10", save=False).findings}
    ok, why = applicable("P24", fs)
    assert not ok and "나은 공유기" in why
    fs = {f.id: f for f in run_all(sim="F25", save=False).findings}
    assert applicable("P24", fs) == (True, "")


def test_p24_sim_moves_and_args():
    ctx, _ = scenario("F25")
    fs = {f.id: f for f in run_all(sim="F25", save=False).findings}
    a = apply_args("P24", ctx, fs)
    assert a == {"Bssid": "70:5d:cc:aa:bb:cc", "WifiProfile": "AY_WiFi", "Guid": "{5A1C2E7B-0C3D-4F1E-9A52-3B7C8D9E0F11}"}
    b = {"guid": "5a1c2e7b-0c3d-4f1e-9a52-3b7c8d9e0f11", "profile": "AY_WiFi", "bssid": "70:5d:cc:11:22:33"}
    assert restore_args("P24", ctx, b) == {"Bssid": "70:5d:cc:11:22:33", "WifiProfile": "AY_WiFi",
                                            "Guid": "5a1c2e7b-0c3d-4f1e-9a52-3b7c8d9e0f11"}
    out, _ = go("F25", ["P24"])
    assert status(out) == [("P24", "fixed")]
    assert "70:5d:cc:11:22:33 → 70:5d:cc:aa:bb:cc" in out["steps"][0]["message"]


def test_p24_verify_rejects_same_or_weaker_ap():
    """같은 공유기에 다시 붙었거나 신호가 안 오르면 실패 → 원래 공유기로 되돌린다."""
    import dataclasses
    from prescriptions.engine import judge_verify
    before = {f.id: f for f in run_all(sim="F25", save=False).findings}
    same = {k: v for k, v in before.items() if k in ("C02", "C04")}
    assert judge_verify("P24", before, same)[0] is False
    after = {f.id: f for f in run_all(sim="F10", save=False, only=["C02", "C04"]).findings}
    assert judge_verify("P24", before, after)[0] is True
    weak = dict(after, C02=dataclasses.replace(after["C02"], metrics=after["C02"].metrics | {"signal": 47}))
    assert judge_verify("P24", before, weak)[0] is False


def test_p24_gateway_checks_bssid_and_guid():
    gw = Gateway(runner=lambda argv, t: (0, b'{"ok":true}', b""))
    argv, _ = gw.build("rx_P24", Action="apply", Bssid="70-5D-CC-AA-BB-CC", WifiProfile="AY WiFi",
                       Guid="{5A1C2E7B-0C3D-4F1E-9A52-3B7C8D9E0F11}")
    assert argv[-6:] == ["-Bssid", "70:5d:cc:aa:bb:cc", "-WifiProfile", "AY WiFi",
                         "-Guid", "5a1c2e7b-0c3d-4f1e-9a52-3b7c8d9e0f11"]
    for bad in ("70:5d:cc:aa:bb", "70:5d:cc:aa:bb:cc;calc", "zz:5d:cc:aa:bb:cc"):
        with pytest.raises(GatewayError):
            gw.build("rx_P24", Action="apply", Bssid=bad, WifiProfile="x")
    with pytest.raises(GatewayError):
        gw.build("bssids", Scan=0, Guid="not-a-guid")
    with pytest.raises(GatewayError):
        gw.run("rx_P24", Action="apply", Bssid="70:5d:cc:aa:bb:cc", WifiProfile="x")   # 승인 없음


def test_bat_files_are_ascii_crlf():
    """실제 사고(11/7): 고장.bat을 고치며 줄 끝이 LF로 바뀜 → cmd가 if ( ) 블록을 잘못 읽어
    'F10은(는) 예상되지 않았습니다'로 실행 불가. bat 파일은 CRLF·ASCII여야 한다."""
    from pathlib import Path
    root = Path(__file__).parent.parent
    bats = [p for p in root.rglob("*.bat") if not {".git", ".venv-build", "build", "dist"} & set(p.parts)]
    assert len(bats) >= 7
    for p in bats:
        b = p.read_bytes()
        assert b.count(b"\n") == b.count(b"\r\n"), f"{p.name}: 줄 끝이 LF"
        assert b.isascii(), f"{p.name}: ASCII 아님"


def test_bat_echo_inside_blocks_has_no_bare_parentheses():
    """실제 사고(11/7): 고장.bat 사용법 안내 'echo ... (manual) F10 normal'이 if ( ) 블록 안에 있어
    cmd가 ')'에서 블록을 끝냄 → 'F10은(는) 예상되지 않았습니다'. 블록 안(들여쓴) echo에는 괄호를 쓰지 않는다 (^( ^)는 허용)."""
    import re
    from pathlib import Path
    root = Path(__file__).parent.parent
    for p in root.rglob("*.bat"):
        if {".git", ".venv-build", "build", "dist"} & set(p.parts):
            continue
        for n, line in enumerate(p.read_bytes().decode("ascii").splitlines(), 1):
            if re.match(r"\s+echo\b", line, re.I):
                assert not re.search(r"(?<!\^)[()]", line), f"{p.name}:{n}: {line.strip()}"


# ---------------------------------------------------------------- P25 같은 공유기의 5GHz 와이파이(다른 이름)로
def _home_bss(**over):
    import json
    from pathlib import Path
    d = json.loads((Path(__file__).parent / "fixtures" / "real_bss" / "bssid.json").read_text(encoding="utf-8"))
    return d | over


def test_p25_same_router_rule():
    from checks.c02_wifi import same_router
    assert same_router("28:4e:e9:29:1d:0c", "28:4e:e9:29:1d:0d")          # 실제 집 공유기 5G / 2.4G
    assert same_router("2a:4e:e9:29:1d:0c", "28:4e:e9:29:1d:0d")          # '임의 주소' 비트만 다름
    assert not same_router("28:4e:e9:29:1d:0c", "28:4e:e9:29:2d:0c")      # 끝 2바이트 차이 4096
    assert not same_router("28:4e:e9:29:1d:0c", "16:7f:67:a1:d8:c6")      # 다른 기기
    assert not same_router("28:4e:e9:29:1d:0c", "28:4e:e9:29:1d:0c")


def test_p25_real_home_router_layout():
    """실제 집 공유기(11/7): 2.4G·5G를 다른 이름으로 내보냄. 2.4G에 붙어 있으면 저장된 5G가 후보"""
    from checks.c02_wifi import band_peer
    on24 = {"ssid": "HOME_2.4G", "bssid": "28:4e:e9:00:00:0d", "profile": "HOME_2.4G", "quality": 80, "state": 1}
    raw = _home_bss(current=on24, profiles=["HOME_2.4G", "HOME_5G"])
    p = band_peer(raw, "HOME_2.4G", "28:4e:e9:00:00:0d", 80, "2.4GHz")
    assert p == {"ssid": "HOME_5G", "profile": "HOME_5G", "bssid": "28:4e:e9:00:00:0c", "quality": 81,
                 "band": "5GHz", "channel": 44}
    assert band_peer(_home_bss(current=on24, profiles=["HOME_2.4G"]), "HOME_2.4G", None, 80, "2.4GHz") is None  # 저장 안 됨
    assert band_peer(_home_bss(profiles=["HOME_2.4G", "HOME_5G"]), "HOME_5G", None, 81, "5GHz") is None          # 이미 5GHz


def test_p25_diagnosis_and_sim_fix():
    run = run_all(sim="F26", save=False)
    d = rule_diagnosis(run.findings)
    assert d["root_cause_check"] == "C04" and d["prescriptions"] == ["P25", "P09", "P10"]
    c2 = next(f for f in run.findings if f.id == "C02")
    assert c2.metrics["band_peer"]["ssid"] == "AY_WiFi_5G" and "같은 공유기의 5GHz 와이파이 있음" in c2.summary
    ctx, _ = scenario("F26")
    fs = {f.id: f for f in run.findings}
    assert apply_args("P25", ctx, fs)["WifiProfile"] == "AY_WiFi_5G" and applicable("P25", fs) == (True, "")
    out, _ = go("F26", ["P25"])
    assert status(out) == [("P25", "fixed")] and "와이파이 AY_WiFi_2.4G → AY_WiFi" in out["steps"][0]["message"]
    assert not applicable("P25", {f.id: f for f in run_all(sim="F10", save=False).findings})[0]


def test_p25_gateway_uses_same_script_as_p24():
    from gateway.write import WRITE_CATALOG
    assert WRITE_CATALOG["rx_P25"].script == WRITE_CATALOG["rx_P24"].script
    gw = Gateway(runner=lambda argv, t: (0, b'{"ok":true}', b""))
    argv, _ = gw.build("rx_P25", Action="apply", Bssid="28:4e:e9:29:1d:0c", WifiProfile="SK_1D0A_5G")
    assert argv[-4:] == ["-Bssid", "28:4e:e9:29:1d:0c", "-WifiProfile", "SK_1D0A_5G"]


def test_p12_guide_for_ping_only_rule():
    """F27: ping만 막는 규칙이면 P12가 적용 대상이고, 안내문은 '웹은 정상, 꼭 고칠 필요 없음'"""
    import dataclasses
    from prescriptions.report import firewall_guide
    from checks.models import Status
    fs = {f.id: f for f in run_all(sim="F10", save=False).findings}
    c8 = fs["C08"]
    fs["C08"] = dataclasses.replace(c8, status=Status.WARNING, metrics=c8.metrics | {
        "issues": [{"level": "warning", "kind": "firewall_ping", "text": "x"}], "firewall_blocks": ["Block ping"]})
    assert applicable("P12", fs) == (True, "")
    g = firewall_guide(fs)
    assert g.startswith("나가는 ping(ICMP)만 막는 방화벽 규칙이 있습니다: 'Block ping'") and "꼭 고칠 필요는 없습니다" in g


def test_root_has_only_user_facing_bat_files():
    """맨 위 폴더에는 사용자용 실행 파일만 (11/9 정리): 개발·검증용은 tools/, 상위 폴더로 옮겨 가서 실행"""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    assert sorted(p.name for p in root.glob("*.bat")) == sorted(["build.bat", "시작.bat"])
    for p in (root / "tools").glob("*.bat"):
        assert 'cd /d "%~dp0.."' in p.read_text(encoding="ascii", errors="replace"), p.name
