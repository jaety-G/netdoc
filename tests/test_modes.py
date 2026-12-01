"""자동 모드 A(연결 복구): 버튼 하나로 진단 → 적용 → 실패 시 AI 재추론 → 다음 라운드."""
import pytest

from checks.diagnose import rule_diagnosis
from checks.runner import run_all
from modes.repair import CONFIRM, make_plan, run_repair
from prescriptions.engine import SimBackend


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    import netdoc_paths
    monkeypatch.setattr(netdoc_paths, "DATA", tmp_path)
    monkeypatch.setattr(netdoc_paths, "RUNS_DIR", tmp_path / "runs")


class FixOnly(SimBackend):
    """이 처방을 적용해야만 고쳐지는 시뮬레이션 (규칙 처방이 빗나가는 상황 만들기)"""
    def __init__(self, sim, fix):
        super().__init__(sim, delay=0)
        self.fix = fix

    def call(self, rx, action, args, chosen_by):
        r = super().call(rx, action, args, chosen_by)
        if action == "apply":
            self.fixed = rx == self.fix
        return r


def fake_ai(answers):
    """라운드마다 정해 둔 처방을 돌려주는 AI. calls에 (시도 기록 길이)를 남긴다."""
    calls = []

    def fn(findings, history):
        calls.append(list(history))
        rx = answers[min(len(calls), len(answers)) - 1]
        d = rule_diagnosis(findings)
        return {"ok": True, "result": d | {"prescriptions": rx, "source": "llm", "title": "AI 판단"}, "warnings": []}
    fn.calls = calls
    return fn


def go(sim, *, backend=None, ai=None, confirm=None):
    run = run_all(sim=sim, save=False)
    ev = []
    rep = run_repair(run, backend=backend or SimBackend(sim, delay=0), emit=lambda k, v: ev.append((k, v)),
                     ai_fn=ai, confirm=confirm)
    return rep, [k for k, _ in ev]


def test_sure_rule_fixes_without_asking_ai():
    """수동 DNS(확정): AI를 부르지 않고 규칙 처방으로 한 번에 고침, 승인 클릭 없음"""
    ai = fake_ai([["P02"]])
    rep, ev = go("F01", ai=ai)
    assert rep["outcome"] == "resolved" and [k["rx"] for k in rep["kept"]] == ["P01"]
    assert ai.calls == [] and "auto_ai_start" not in ev and len(rep["rounds"]) == 1


def test_normal_pc_does_nothing():
    rep, _ = go("F10")
    assert rep["outcome"] == "normal" and rep["rounds"] == []


def test_unsure_rule_tries_light_fixes_before_ai():
    """무선 손실(짐작)이라도 규칙 처방이 가벼우면(몇 초, 되돌릴 수 있음) 먼저 해 보고, 들으면 AI를 부르지 않음
    (AI는 이 노트북에서 한 번에 1~2.5분. 실제 PC 11/9: AI가 2분 35초 걸려 규칙과 같은 처방을 고름)"""
    ai = fake_ai([["P10"]])
    rep, ev = go("F07", ai=ai)
    assert rep["rounds"][0]["source"] == "rule" and rep["rounds"][0]["plan"][0] == "P09"
    assert rep["outcome"] == "resolved" and "auto_ai_start" not in ev
    # 그동안 AI는 뒤에서 미리 따져 둠 (규칙 처방이 들었으니 쓰지 않고 참고로만)
    assert "auto_ai_bg" in ev and len(ai.calls) <= 1


def test_unsure_rule_with_heavy_fix_asks_ai_first():
    """규칙 처방에 확인이 필요한 큰 처방(P22 초기화)이 있으면 AI가 먼저 따져 봄 (F28: 방화벽을 찾아냄)"""
    ai = fake_ai([["P12"]])
    rep, ev = go("F28", ai=ai, confirm=lambda rx, why: False)
    assert ai.calls and rep["rounds"][0]["source"] == "ai"


def test_failed_round_goes_back_to_ai_with_history():
    """1라운드 규칙 처방(P01)이 효과 없음 → 되돌림 → 시도 기록을 받은 AI가 P02를 골라 2라운드에서 고침"""
    ai = fake_ai([["P02"]])
    rep, _ = go("F01", backend=FixOnly("F01", "P02"), ai=ai)
    assert [r["plan"] for r in rep["rounds"]] == [["P01"], ["P02"]]
    assert {r["rx"] for r in rep["reverted"]} == {"P01"}
    assert rep["outcome"] == "resolved" and rep["kept"][0]["rx"] == "P02"
    assert len(ai.calls) == 1 and {h["rx"] for h in ai.calls[0]} == {"P01"}


def test_wireless_loss_goes_to_other_ap_instead_of_ai():
    """노트북↔공유기 구간(C04) 문제는 PC 처방(P09·P10)이 안 들으면 AI에게 다시 묻지 않고 끝 → 다른 공유기 우회로
    (실제 PC 11/9 14:12: Windows가 끊긴 뒤 신호 65% 공유기에 붙어 공유기까지 손실 34%)"""
    ai = fake_ai([["P06"]])
    rep, _ = go("F07", backend=FixOnly("F07", "P06"), ai=ai)
    # AI는 규칙 처방 동안 뒤에서 미리 따져 볼 수는 있지만, 그 판단을 기다리거나 쓰지 않음
    assert all(r["source"] == "rule" for r in rep["rounds"]) and rep["outcome"] == "no_more" and len(rep["rounds"]) == 1
    assert rep["after"]["root"] == "C04"


def test_no_ai_stops_when_rule_has_nothing_new():
    rep, _ = go("F07", backend=FixOnly("F07", "P06"))
    assert rep["outcome"] == "no_more" and len(rep["rounds"]) == 1
    assert rep["summary"].startswith("아직 해결하지 못했어요")


def test_irreversible_reset_needs_permission():
    """공유기 너머 문제(짐작): AI가 P22(초기화)를 골라도 허락이 없으면 하지 않는다. 신고서(P13)는 자동 모드에서 안 씀"""
    asked = []
    rep, ev = go("F09", ai=fake_ai([["P22", "P13"]]), confirm=lambda rx, why: asked.append(rx) or False)
    assert asked == ["P22"] and "auto_confirm" in ev
    assert all(s["rx"] not in ("P22", "P13") for r in rep["rounds"] for s in r["steps"])
    assert rep["outcome"] == "no_more" and rep["guides"] == [] and rep["after"]["root"] == "C05"


def test_plan_puts_workarounds_last_and_skips_tried():
    rule = {"prescriptions": ["P19", "P13", "P06"]}
    ai = {"ok": True, "result": {"prescriptions": ["P22", "P02"]}}
    plan, source, chosen = make_plan(rule, ai, {"P02"}, use_ai=True)
    assert plan == ["P06", "P22", "P19"] and source == "ai" and chosen["P22"] == "ai" and chosen["P06"] == "rule"
    assert set(CONFIRM) == {"P22", "P23"}


def test_rule_sure_flags():
    sure = rule_diagnosis(run_all(sim="F01", save=False).findings)
    unsure = rule_diagnosis(run_all(sim="F07", save=False).findings)
    p24 = rule_diagnosis(run_all(sim="F25", save=False).findings)
    assert sure["sure"] and not unsure["sure"] and p24["sure"]


def test_ai_history_text_and_tried_removed():
    from ai.netdoc import diagnose
    fs = run_all(sim="F07", save=False).findings

    class C:
        model = "fake"
        def __init__(self):
            self.inputs = []
        def chat(self, text):
            import json
            self.inputs.append(text)
            return {"message": {"content": json.dumps({
                "status": "주의", "title": "x", "root_cause_check": "C04", "cause": "x", "evidence": ["C04"],
                "consequences": [], "fixable": True, "prescriptions": ["P10", "P09"], "explain": "x"})}}
    c = C()
    r = diagnose(fs, c, history=[{"rx": "P10", "status": "rolled_back", "message": "효과 없음"}])
    assert "[이미 시도한 처방]" in c.inputs[0] and "P10 MIMO 절전 끄기: 효과 없어 되돌림" in c.inputs[0]
    assert r["result"]["prescriptions"] == ["P09"] and any("이미 시도한" in w for w in r["warnings"])


# ---------------------------------------------------------------- B 속도 개선
from modes.speed import SimSpeedBackend, better, bottleneck, candidates, run_speed  # noqa: E402


def speed(sim, **kw):
    plan_fn = kw.pop("plan_fn", None)
    fs = run_all(sim=sim, save=False).findings
    ev = []
    rep = run_speed(fs, backend=SimSpeedBackend(sim, **kw), emit=lambda k, v: ev.append((k, v)), plan_fn=plan_fn)
    return rep, [k for k, _ in ev]


def test_speed_keeps_only_what_measurably_helps():
    """약한 공유기(F25): 다른 공유기 2곳에 실제로 붙어 재 봄 → 센 공유기(40 → 82Mbps)는 남기고,
    2.4GHz 공유기와 효과 없는 MIMO 절전 끄기는 되돌림"""
    rep, ev = speed("F25")
    assert [t["key"] for t in rep["trials"]] == ["AP-70:5d:cc:aa:bb:cc", "AP-70:5d:cc:11:22:32", "P10"]
    assert [t["key"] for t in rep["kept"]] == ["AP-70:5d:cc:aa:bb:cc"]
    assert [t["key"] for t in rep["reverted"]] == ["AP-70:5d:cc:11:22:32", "P10"]
    assert rep["before"]["down_mbps"] == 40.0 and rep["after"]["down_mbps"] == 82.0
    assert rep["summary"].startswith("빨라졌어요: 40 → 82Mbps (다른 공유기로: 같은 이름의 다른 공유기)")
    assert ev[0] == "speed_measure" or "speed_start" in ev
    assert any(n["where"] == "wifi" for n in rep["bottlenecks"])
    assert rep["faster"] is True


def test_speed_summary_says_faster_only_when_last_measure_is():
    """남긴 설정이 있어도 마지막 측정이 처음보다 확실히 빠를 때만 '빨라졌어요' (12/2: 실제로 '빨라졌어요: 10.3 → 8.8Mbps'가 나옴)"""
    from modes.speed import clearly_faster, speed_summary
    from server.assist_api import fix_summary
    assert clearly_faster(10.3, 8.8, 0.1) is False and clearly_faster(40, 82, 0.1) is True
    assert clearly_faster(50, 55, 0.0) is False            # 12% 미만은 흔들림으로 봄
    assert clearly_faster(None, 30, 0.1) is None             # 다운로드를 안 잼
    rep = {"before": {"down_mbps": 10.3}, "after": {"down_mbps": 8.8}, "kept": [{"name": "5GHz 우선"}],
           "trials": [{}], "bottlenecks": [], "faster": False}
    s = speed_summary(rep)
    assert not s.startswith("빨라졌어요") and "10.3 → 8.8Mbps로 낮게 나왔어요" in s and "5GHz 우선" in s
    assert "빨라지지 않았어요" in fix_summary({"repair": {"outcome": "normal"}, "speed": rep})
    rep |= {"after": {"down_mbps": 30.0}, "faster": True}
    assert speed_summary(rep).startswith("빨라졌어요: 10.3 → 30Mbps")
    assert "속도 10 → 30Mbps" in fix_summary({"repair": {"outcome": "normal"}, "speed": rep})


def test_speed_normal_pc_reverts_everything():
    rep, _ = speed("F10", base=600)
    assert rep["kept"] == [] and rep["summary"] == "이미 이 PC가 낼 수 있는 속도에 가까워요."
    # 와이파이 연결은 1201Mbps인데 40Mbps → 회선 한계라 PC로는 못 고친다고 알려 줌
    rep, _ = speed("F10")
    assert rep["kept"] == [] and rep["summary"].startswith("PC 쪽에서는 더 빠르게 할 곳을 찾지 못했어요")
    assert rep["bottlenecks"][0]["where"] == "line"


def test_speed_small_gain_inside_noise_is_reverted():
    """측정이 ±10% 흔들리는 망에서 5% 나아진 건 우연일 수 있어 되돌림"""
    rep, _ = speed("F07", effects={"P09": 1.05, "P10": 1.0}, noise=0.1, ap={"70:5d:cc:aa:bb:cc": 1.05})
    assert rep["kept"] == [] and rep["noise_pct"] > 15


def test_speed_metered_uses_link_rate_not_download():
    """휴대폰 핫스팟 같은 데이터 요금 망: 다운로드 없이 연결 속도·공유기 지연으로 판단"""
    rep, ev = speed("F25", metered=True)
    assert rep["metered"] and rep["before"]["down_mbps"] is None
    assert [t["rx"] for t in rep["kept"]] == ["P24"] and "연결 속도" in rep["kept"][0]["message"]


def test_speed_ai_can_reorder_candidates():
    calls = []
    def plan_fn(facts, cands):
        calls.append(cands)
        return {"order": ["P10", "P99"], "reason": "MIMO 절전부터"}
    rep, _ = speed("F07", plan_fn=plan_fn)         # 공유기 후보는 늘 먼저 재고, AI는 설정 처방의 순서를 정한다
    assert calls == [["P09", "P10"]] and rep["plan"]["order"] == ["P10", "P09"] and rep["plan"]["source"] == "ai"


def test_speed_candidates_and_bottlenecks():
    fs = {f.id: f for f in run_all(sim="F07", save=False).findings}
    assert candidates(fs) == ["P09", "P10"]
    necks = bottleneck(fs, {"down_mbps": 30, "background": {"rx_mbps": 6.0, "tx_mbps": 0.5}, "bloat_ms": 180})
    assert [n["where"] for n in necks] == ["wifi", "pc", "router"]
    fs10 = {f.id: f for f in run_all(sim="F10", save=False).findings}
    line = bottleneck(fs10, {"down_mbps": 95, "bloat_ms": 10})       # 연결 1201Mbps인데 95Mbps → 회선 한계
    assert [n["where"] for n in line] == ["line"] and not line[0]["fixable"]


def test_better_requires_clear_gain_and_no_latency_blowup():
    best = {"down_mbps": 50, "load_ext": {"median_ms": 40}}
    assert better({"down_mbps": 58, "load_ext": {"median_ms": 40}}, best, 0.0, False)[0]
    assert not better({"down_mbps": 54, "load_ext": {"median_ms": 40}}, best, 0.0, False)[0]
    assert not better({"down_mbps": 80, "load_ext": {"median_ms": 200}}, best, 0.0, False)[0]


def test_real_pc_speed_probe():
    """실제 PC(11/7, 집 5GHz): 25MB를 0.8초에 받음 → 268Mbps, 다운로드 중 지연 증가 17ms. 다음 측정은 60MB로 늘림"""
    import json
    from pathlib import Path
    from checks.speed import analyze
    from modes.speed import next_size_mb
    raw = json.loads((Path(__file__).parent / "fixtures" / "real_speed" / "speed.json").read_text(encoding="utf-8"))
    a = analyze(raw)
    assert 260 <= a["down_mbps"] <= 275 and a["idle_ext"]["median_ms"] == 4 and a["bloat_ms"] == 17
    assert not a["metered"] and a["background"]["rx_mbps"] < 1
    assert next_size_mb(a["down_mbps"], raw["load"]["ms"], 25) == 60
    assert next_size_mb(40, 5000, 25) == 25


def test_repair_ends_resolved_when_only_unfixable_warning_left():
    """실제 PC(11/7) A모드: DNS를 P01로 고쳤는데 남은 '잦은 끊김(주의, 처방 없음)' 때문에
    'PC에서는 고칠 수 없는 문제예요'로 끝났음 → 고친 것으로 끝내고 남은 주의는 참고로"""
    import dataclasses
    from checks.models import Status

    class Drops(SimBackend):
        def recheck(self, progress):
            run = super().recheck(progress)
            run.findings = [dataclasses.replace(f, status=Status.WARNING, metrics=f.metrics | {"abnormal": 24, "days": 3})
                            if f.id == "C09" else f for f in run.findings]
            return run
    rep, _ = go("F01", backend=Drops("F01", delay=0))
    assert rep["outcome"] == "resolved" and len(rep["rounds"]) == 1
    assert rep["summary"] == "고쳤어요: DNS 설정 오류 (참고: 잦은 끊김)"


def test_speed_retries_smaller_when_big_download_fails():
    """실제 PC(11/7): 60MB로 늘린 두 번째 측정 실패 → 기록에 오류를 남기고 25MB로 다시 재서 계속"""
    fs = run_all(sim="F25", save=False).findings
    b = SimSpeedBackend("F25")
    b.fail_at = {3}            # 1: 망 확인(다운로드 없음), 2: 처음 측정 1, 3: 처음 측정 2 (늘린 크기)
    b.size_mb = 60
    ev = []
    rep = run_speed(fs, backend=b, emit=lambda k, v: ev.append((k, v)))
    assert "speed_retry" in [k for k, _ in ev] and b.size_mb == 25 and b.max_size_mb == 25
    assert rep["measurements"][1]["errors"] and rep["before"]["down_mbps"] == 40.0
    assert [t["rx"] for t in rep["kept"]] == ["P24"]


def test_background_traffic_threshold_scales_with_line():
    """실제 PC(11/7): 324Mbps 회선에서 측정 전 1.1Mbps 오간 것을 '백그라운드 전송 병목'이라고 함 → 회선의 5%(최소 2Mbps)부터"""
    fs = {f.id: f for f in run_all(sim="F10", save=False).findings}
    assert bottleneck(fs, {"down_mbps": 900, "background": {"rx_mbps": 1.12, "tx_mbps": 0.03}}) == []
    assert [n["where"] for n in bottleneck(fs, {"down_mbps": 900, "background": {"rx_mbps": 60, "tx_mbps": 1}})] == ["pc"]


def test_speed_moves_to_5ghz_network_of_same_router():
    """2.4GHz(다른 이름)에 붙은 집(F26): B모드가 P25를 먼저 시도해 남기고, 효과 없는 나머지는 되돌림"""
    rep, _ = speed("F26")
    assert rep["trials"][0]["key"] == "AP-70:5d:cc:aa:bb:ce" and rep["kept"][0]["name"] == "다른 공유기로: 같은 공유기의 5GHz 와이파이"
    assert next(t for t in rep["trials"] if t["rx"] == "P09")["result"] == "skipped"   # 이미 5GHz라 필요 없음
    assert any("5GHz 와이파이" in n["text"] for n in rep["bottlenecks"])


def test_ai_with_different_root_replaces_rule_prescriptions():
    """규칙이 짐작('공유기와 통신 안 됨' → P06·P07)인데 AI가 다른 원인(C08 방화벽)을 짚으면 AI 처방만 쓴다"""
    rule = {"prescriptions": ["P06", "P07"], "root_cause_check": "C04"}
    ai = {"ok": True, "result": {"prescriptions": ["P12"], "root_cause_check": "C08"}}
    assert make_plan(rule, ai, set(), use_ai=True)[0] == ["P12"]
    same = {"ok": True, "result": {"prescriptions": ["P07"], "root_cause_check": "C04"}}
    assert make_plan(rule, same, set(), use_ai=True)[0] == ["P07", "P06"]


def test_ping_only_block_is_internet_ok():
    """F27(실제 PC 11/8): 규칙이 '방화벽이 ping만 막음'(확정)으로 보고, A모드는 설정을 바꾸지 않고 '인터넷은 정상'으로 끝"""
    d = rule_diagnosis(run_all(sim="F27", save=False).findings)
    assert d["root_cause_check"] == "C08" and d["prescriptions"] == ["P12"] and d["status"] == "주의" and d["sure"]
    ai = fake_ai([["P06", "P07"]])
    rep, ev = go("F27", ai=ai)
    assert ai.calls == [] and rep["outcome"] == "guide" and rep["kept"] == [] and rep["reverted"] == []
    assert rep["summary"].startswith("인터넷은 정상이에요") and rep["guides"][0]["rx"] == "P12"
    assert "꼭 고칠 필요는 없습니다" in rep["guides"][0]["text"]


# ---------------------------------------------------------------- AI 정밀 진단 (추가 검사)
def test_probes_find_firewall_rule_blocking_one_site():
    """F28: 방화벽이 구글 주소 대역만 막음. 사이트별 연결 → 구글·유튜브만 실패, 방화벽 규칙 자세히 → 그 주소를 막는 규칙"""
    from checks.simulate import probe_runner
    from modes.probe import results_text, run_probes
    from prescriptions.catalog import applicable
    from prescriptions.report import firewall_guide
    run = run_all(sim="F28", save=False)
    fs = {f.id: f for f in run.findings}
    assert not applicable("P12", fs)[0]                       # 기본 검사만으로는 방화벽 안내 대상이 아님
    res = run_probes(["firewall"], probe_runner("F28"), fs, run.context)
    assert [r["id"] for r in res] == ["sites", "firewall"]     # 주소를 알려고 sites를 먼저
    assert "www.google.com (142.250.196.100): 연결 실패" in res[0]["text"]
    assert "www.naver.com (223.130.200.236): 연결됨" in res[0]["text"]
    assert "규칙 'NetDoc F28 block Google addresses'" in res[1]["text"] and "www.youtube.com" in res[1]["text"]
    assert fs["C08"].metrics["addr_block_hit"] == ["NetDoc F28 block Google addresses"]
    assert applicable("P12", fs) == (True, "")
    g = firewall_guide(fs)
    assert g.startswith("특정 사이트의 주소를 막는 방화벽 규칙이 있습니다: 'NetDoc F28 block Google addresses'")
    assert "[추가 검사]" in results_text(res)


def test_probe_texts_for_path_mtu_dns():
    from checks.simulate import probe_runner
    from modes.probe import run_probes
    run = run_all(sim="F10", save=False)
    res = {r["id"]: r["text"] for r in run_probes(["path", "mtu", "dns", "nope"], probe_runner("F10"),
                                                     {f.id: f for f in run.findings}, run.context)}
    assert res["path"].startswith("1구간 192.168.0.1") and res["path"].endswith("도착")
    assert res["mtu"] == "1500바이트 패킷까지 지나감 (MTU 정상)"
    assert res["dns"].startswith("192.168.0.1: 성공 3/3")
    assert "nope" not in res


def test_plan_probes_keeps_only_catalog_ids():
    from ai.netdoc import plan_probes

    class C:
        def chat_custom(self, system, content, schema):
            self.got = (content, schema)
            return {"message": {"content": '{"hypotheses": ["방화벽", "DNS"], "probes": ["SITES", "rm -rf", "firewall", "sites"], "why": "일부 사이트만"}'}}
    c = C()
    p = plan_probes("C07 웹 접속: 문제", "sites: ...", ["sites", "firewall", "path"], c)
    assert p == {"hypotheses": ["방화벽", "DNS"], "probes": ["sites", "firewall"], "why": "일부 사이트만"}
    assert c.got[1]["properties"]["probes"]["items"]["enum"] == ["sites", "firewall", "path"]


def test_sites_failure_adds_firewall_match_automatically():
    """실제 AI가 'sites'만 골라도, 실패한 사이트가 있고 특정 주소 차단 규칙이 있으면 규칙 대조를 붙인다"""
    from checks.simulate import probe_runner
    from modes.probe import run_probes
    run = run_all(sim="F28", save=False)
    res = run_probes(["sites"], probe_runner("F28"), {f.id: f for f in run.findings}, run.context)
    assert [r["id"] for r in res] == ["sites", "firewall"] and "NetDoc F28" in res[1]["text"]
    run10 = run_all(sim="F10", save=False)
    assert [r["id"] for r in run_probes(["sites"], probe_runner("F10"), {f.id: f for f in run10.findings}, {})] == ["sites"]


# ---------------------------------------------------------------- D 더 좋은 공유기로 (실험)
from modes.roam import SimRoamBackend, candidates as roam_candidates, run_roam  # noqa: E402


def roam(sim, speeds):
    fs = run_all(sim=sim, save=False).findings
    b = SimRoamBackend(sim, speeds)
    ev = []
    rep = run_roam(fs, backend=b, emit=lambda k, v: ev.append((k, v)))
    return rep, b, [k for k, _ in ev]


def test_roam_moves_to_faster_ap_and_back_from_worse():
    """F25: 약한 공유기(40Mbps) → 같은 이름의 센 공유기(120Mbps)로 옮겨 남기고, 다음 후보(30Mbps)는 재 보고 되돌아옴"""
    rep, b, ev = roam("F25", {"70:5d:cc:11:22:33": 40, "70:5d:cc:aa:bb:cc": 120, "70:5d:cc:11:22:32": 30})
    assert [t["ap"]["bssid"] for t in rep["trials"]] == ["70:5d:cc:aa:bb:cc", "70:5d:cc:11:22:32"]
    assert [t["result"] for t in rep["trials"]] == ["kept", "reverted"]
    assert rep["moved"] and b.cur == "70:5d:cc:aa:bb:cc" and rep["after"]["down_mbps"] == 120
    assert ev[0] == "roam_scan" and ev[-1] == "roam_done"


def test_roam_escapes_ap_whose_internet_is_dead():
    """신호는 좋은데 그 공유기만 인터넷이 안 됨(학교에서 공유기 한 대 고장) → 신호가 비슷한 다른 공유기로 옮겨 다시 연결"""
    rep, b, _ = roam("F10", {"70:5d:cc:aa:bb:cc": None, "70:5d:cc:aa:bb:cb": 80})
    assert rep["moved"] and b.cur == "70:5d:cc:aa:bb:cb"
    assert rep["summary"].startswith("인터넷이 안 되던 공유기에서 되는 공유기로 옮겼어요")
    assert rep["trials"][0]["message"] == "지금까지의 공유기는 인터넷이 안 됐는데 여기는 됨"


def test_roam_stays_when_current_is_best_and_includes_band_peer():
    rep, b, _ = roam("F10", {"70:5d:cc:aa:bb:cc": 300, "70:5d:cc:aa:bb:cb": 90})
    assert not rep["moved"] and b.cur == "70:5d:cc:aa:bb:cc" and rep["summary"] == "지금 공유기가 가장 좋아요. 그대로 두었어요."
    # 같은 공유기의 5GHz 와이파이(다른 이름, 저장됨)도 후보 (F26)
    from checks.simulate import scenario
    _, raws = scenario("F26")
    cs = roam_candidates(raws["C02"]["bss"])
    assert cs[0]["kind"] == "같은 공유기의 5GHz 와이파이" and cs[0]["ssid"] == "AY_WiFi_5G"


def test_roam_without_candidates_or_wifi():
    assert roam_candidates({"current": {"ssid": "X", "bssid": "aa:aa:aa:aa:aa:01"},
                            "bss": [{"ssid": "X", "bssid": "aa:aa:aa:aa:aa:02", "quality": 20, "freq_khz": 5180000}]}) == []
    rep, _, _ = roam("F11", {})
    assert not rep["moved"] and "와이파이에 연결돼 있지 않아" in rep["summary"]


def test_detour_to_other_ap_when_problem_is_outside_pc():
    """A모드가 못 고친 PC 밖 문제(공유기 너머, C05): 같은 와이파이의 다른 공유기로 우회해 다시 연결 (학교 실제 PC 11/9)"""
    from modes.roam import SimRoamBackend, detour, should_detour
    run = run_all(sim="F09", save=False)
    rep, _ = go("F09")
    assert should_detour(rep, run.findings)
    ev = []
    d = detour(run.findings, backend=SimRoamBackend("F09", {"70:5d:cc:aa:bb:cc": None, "70:5d:cc:aa:bb:cb": 25}),
               emit=lambda k, v: ev.append(k))
    assert ev[0] == "auto_detour_start" and d["moved"] and d["summary"].startswith("다른 공유기로 옮겨 다시 연결했어요")
    assert not should_detour({"outcome": "resolved", "after": {"root": "C05"}}, run.findings)
    assert not should_detour({"outcome": "no_more", "after": {"root": "C06"}}, run.findings)   # DNS는 공유기를 바꿔도 같음


# ---------------------------------------------------------------- 속도 등급 (이 와이파이 기준)
from modes import grade  # noqa: E402

SCHOOL = [8.7, 66.4, 40.4, 12.1, 72.0, 32.1, 21.6, 6.7]     # 학교 실제 PC 11/9 (ANYANG_UNIV, D·B 모드)


def test_grade_is_relative_to_this_wifi():
    """학교 와이파이는 절대 기준(100Mbps)이면 늘 '보통' 이하 → 이곳에서 실제로 나온 속도를 기준으로"""
    ref = grade.reference(SCHOOL)
    assert ref == 66.4                                         # 최고값(72) 대신 상위 10% 지점
    assert grade.level(72.0, ref) == "fast" and grade.level(40.4, ref) == "normal"
    assert grade.level(8.7, ref) == "slow"
    # 집(300Mbps대)에서는 같은 72Mbps도 느림
    assert grade.level(72.0, grade.reference([227, 331, 300, 64, 311])) == "slow"
    assert grade.level(None, ref) is None and grade.reference([]) is None


def test_grade_needs_history_or_other_ap():
    one = [{"ssid": "AY", "bssid": "a", "down_mbps": 40.0}, {"ssid": "AY", "bssid": "a", "down_mbps": 41.0}]
    g = grade.assess("AY", 40.0, 41.0, one, [])
    assert not g["sure"] and g["after"] is None and "기록을 모으는 중" in g["text"]
    g = grade.assess("AY", 40.0, 41.0, one, [80.0, 82.0, 78.0])          # 지난 기록이 있으면 매김
    assert g["sure"] and g["after"] == "normal"
    two = one + [{"ssid": "AY", "bssid": "b", "down_mbps": 90.0}]          # 이번에 다른 공유기도 쟀으면 매김
    g = grade.assess("AY", 8.7, 90.0, two, [])
    assert g["sure"] and (g["before"], g["after"]) == ("slow", "fast")
    assert g["text"].startswith("'AY'에서 느림 → 빠름") and g["usage"]


def test_store_keeps_speeds_per_wifi(tmp_path):
    from storage.db import Store
    s = Store(tmp_path / "t.db")
    s.save_speeds([{"ssid": "AY", "bssid": "A", "down_mbps": 50}, {"ssid": "HOME", "bssid": "b", "down_mbps": 300},
                   {"ssid": "AY", "bssid": "c", "down_mbps": None}], "B")
    assert s.speeds_for(["AY"]) == [50] and sorted(s.speeds_for(["AY", "HOME"])) == [50, 300]
    assert s.speeds_for([]) == []


def test_speed_report_has_grade_and_saves_history(tmp_path):
    """B 모드: 다른 공유기까지 재므로 처음 가는 곳도 등급이 나오고, 잰 값은 기록에 남아 다음 기준이 됨"""
    from storage.db import Store
    st = Store(tmp_path / "t.db")
    fs = run_all(sim="F25", save=False).findings
    rep = run_speed(fs, backend=SimSpeedBackend("F25"), emit=lambda k, v: None, store=st, run_id="r1")
    g = rep["grade"]
    assert g["ssid"] == "AY_WiFi" and g["sure"] and g["after"] == "fast"
    assert len(st.speeds_for(["AY_WiFi"])) >= 4
    # 데이터 요금 망: 다운로드를 안 하므로 등급 없음
    rep = run_speed(run_all(sim="F10", save=False).findings, backend=SimSpeedBackend("F10", metered=True),
                    emit=lambda k, v: None)
    assert rep["grade"] is None


def test_roam_saves_speeds_for_grade(tmp_path):
    from storage.db import Store
    st = Store(tmp_path / "t.db")
    fs = run_all(sim="F25", save=False).findings
    run_roam(fs, backend=SimRoamBackend("F25", {}), emit=lambda k, v: None, store=st)
    assert len(st.speeds_for(["AY_WiFi"])) >= 2


# ---------------------------------------------------------------- 학교 실제 PC 11/9: 공유기 응답 없음 (10분 걸린 사례)
def _school_gw_dead():
    from pathlib import Path
    return run_all(replay=Path(__file__).parent / "fixtures" / "real_school_gw_dead", save=False)


def test_real_school_router_dead_is_sure_without_ai():
    """공유기 ping 손실 100% + 웹 전부 실패 → '공유기와 통신 안 됨' 확정. AI 없이 재연결부터"""
    d = rule_diagnosis(_school_gw_dead().findings)
    assert d["title"] == "공유기와 통신 안 됨" and d["root_cause_check"] == "C04" and d["sure"]
    assert d["prescriptions"] == ["P06", "P07"]


def test_ai_cannot_skip_a_broken_lower_layer():
    """실제 PC: AI가 C04 손실 100%를 두고 '공유기까지 정상, 특정 사이트 차단(C07)' → P22. 아래층 고장을 건너뛴 판단은 버림"""
    rule = rule_diagnosis(_school_gw_dead().findings)
    ai = {"ok": True, "result": {"root_cause_check": "C07", "prescriptions": ["P22"]}}
    plan, source, _ = make_plan(rule, ai, set(), use_ai=True)
    assert plan == ["P06", "P07"] and source == "rule"
    same = {"ok": True, "result": {"root_cause_check": "C04", "prescriptions": ["P07"]}}
    assert make_plan(rule, same, set(), use_ai=True)[0][0] == "P07"     # 같은 층이면 AI 순서를 따름


def test_router_dead_stops_after_pc_fixes_fail_without_asking_ai():
    """재연결·어댑터 재시작이 안 들으면 AI에 다시 묻지 않고 끝냄 → 다른 공유기 우회로 (AI 한 번에 2분 넘게 걸림)"""
    run = _school_gw_dead()

    class StaysBroken(SimBackend):       # 무엇을 해도 그대로 끊겨 있는 학교 공유기
        def verify(self, checks):
            return {f.id: f for f in _school_gw_dead().findings if f.id in checks}

        def recheck(self, progress):
            return _school_gw_dead()

    ai = fake_ai([["P22"]])
    rep = run_repair(run, backend=StaysBroken("F10", delay=0), emit=lambda k, v: None, ai_fn=ai,
                     confirm=lambda rx, why: False)
    assert ai.calls == [] and rep["outcome"] == "no_more"
    assert len(rep["rounds"]) == 1 and rep["rounds"][0]["source"] == "rule"


def test_speed_skips_access_points_already_tried():
    fs = run_all(sim="F25", save=False).findings
    rep = run_speed(fs, backend=SimSpeedBackend("F25"), emit=lambda k, v: None, skip_aps={"70:5D:CC:AA:BB:CC"})
    keys = [t["key"] for t in rep["trials"]]
    assert "AP-70:5d:cc:aa:bb:cc" not in keys and any(k.startswith("AP-") for k in keys)


def test_wifi_recheck_reuses_context():
    """속도 모드가 측정마다 와이파이 상태를 볼 때 기준 정보(약 10초)를 다시 모으지 않음"""
    from checks.simulate import scenario
    from gateway.readonly import CmdResult
    ctx, _ = scenario("F10")
    calls = []

    class GW:
        audit: list = []

        def run(self, cmd_id, requester="rule", approved=False, chosen_by="", **args):
            calls.append(cmd_id)
            return CmdResult(cmd_id, 0, "", "", 1, {})

    run_all(only=["C02"], save=False, gateway=GW(), context=ctx)
    assert "context" not in calls


def test_real_school_no_ip_fixed_by_rule_without_ai():
    """학교 실제 PC 11/9: IP를 못 받음(169.254) → 규칙 처방 P03(IP 다시 받기)으로 고침. 전에는 AI 두 번(5분)에 우회까지 8분.
    고친 뒤 웹은 되고 무선 손실 2%·외부 ping 손실 30%만 남음 → A는 여기서 끝 (속도·손실은 B가 맡음)"""
    from pathlib import Path
    fx = Path(__file__).parent / "fixtures"
    before = run_all(replay=fx / "real_school_no_ip", save=False)
    after = lambda: run_all(replay=fx / "real_school_no_ip_after", save=False)   # noqa: E731

    class IpRenewFixes(SimBackend):
        def verify(self, checks):
            return {f.id: f for f in (after() if self.fixed else before).findings if f.id in checks}

        def recheck(self, progress):
            return after() if self.fixed else before

        def call(self, rx, action, args, chosen_by):
            r = super().call(rx, action, args, chosen_by)
            if action == "apply" and rx == "P03":
                self.fixed = True
            return r

    ai = fake_ai([["P22"]])
    rep = run_repair(before, backend=IpRenewFixes("F10", delay=0), emit=lambda k, v: None, ai_fn=ai,
                     confirm=lambda rx, why: False)
    # AI는 규칙 처방 동안 뒤에서 미리 따져 볼 수는 있지만, 그 판단을 기다리거나 쓰지 않음
    assert all(r["source"] == "rule" for r in rep["rounds"]) and rep["outcome"] == "resolved" and rep["kept"][0]["rx"] == "P03"
    assert len(rep["rounds"]) == 1
    from modes import roam
    assert not roam.should_detour(rep, after().findings)


def test_school_ping_loss_with_web_ok_is_only_a_warning():
    """외부 ping 일부 손실(학교 6~38%)인데 웹·DNS 정상 → '주의', 고칠 것 없음 (전에는 '문제'라 속도 재기도 건너뜀)"""
    from pathlib import Path
    d = rule_diagnosis(run_all(replay=Path(__file__).parent / "fixtures" / "real_school_no_ip_after", save=False).findings)
    assert d["status"] == "주의"
    d = rule_diagnosis(run_all(sim="X05", save=False).findings)
    assert d["status"] == "주의" and d["title"] == "외부 ping 일부 손실 (웹은 정상)" and d["prescriptions"] == []


# ---------------------------------------------------------------- 공유기 묶음 풀기 (11/9 학교: 넷닥을 돌린 뒤 자주 끊김)
def test_roam_releases_the_pin_after_choosing():
    """공유기를 BSSID 목록으로 붙이면 그 연결 동안 다른 공유기로 못 옮김 → 고른 뒤 프로필로만 다시 연결해 풀어 둠"""
    fs = run_all(sim="F25", save=False).findings
    b = SimRoamBackend("F25", {"70:5d:cc:aa:bb:cc": 120.0, "70:5d:cc:11:22:32": 30.0})
    ev = []
    rep = run_roam(fs, backend=b, emit=lambda k, v: ev.append((k, v)))
    assert rep["moved"] and getattr(b, "released", False) and rep["release"]["released"]
    assert any(k == "roam_release" for k, _ in ev)


def test_release_repins_when_windows_picks_a_slower_ap():
    """풀었더니 Windows가 재 보니 더 느렸던 공유기를 고르면, 고른 공유기로 다시 붙임 (자동으로 옮겨 다니는 것은 포기)"""
    fs = run_all(sim="F25", save=False).findings
    b = SimRoamBackend("F25", {"70:5d:cc:aa:bb:cc": 120.0, "70:5d:cc:11:22:32": 30.0})
    first = (b.bss.get("current") or {}).get("bssid")
    b.windows_picks = first                                       # 처음의 느린 공유기
    rep = run_roam(fs, backend=b, emit=lambda k, v: None)
    assert rep["release"]["repinned"] and b.cur == "70:5d:cc:aa:bb:cc"


def test_speed_releases_after_access_point_trials():
    fs = run_all(sim="F25", save=False).findings
    b = SimSpeedBackend("F25")
    rep = run_speed(fs, backend=b, emit=lambda k, v: None)
    assert getattr(b, "released", False) and rep["release"]["released"]
    rep = run_speed(run_all(sim="F10", save=False).findings, backend=SimSpeedBackend("F10"), emit=lambda k, v: None)
    assert rep["release"] is None or rep["release"]["released"]


# ---------------------------------------------------------------- AI 활용 (11/11): 안내 마무리 · 미리 생각 · 증상
def _ai_says(result: dict, delay: float = 0.0, cancellable: bool = False):
    """정해 둔 판단을 돌려주는 AI. delay초 걸리고, cancellable이면 취소 신호를 받는다"""
    import threading
    import time as _t
    calls, cancels = [], []

    def fn(findings, history, cancel=None):
        calls.append(list(history))
        if cancel is not None:
            cancels.append(cancel)
        end = _t.monotonic() + delay
        while _t.monotonic() < end:
            if cancel is not None and cancel.is_set():
                return {"ok": False, "cancelled": True, "error": "취소"}
            _t.sleep(0.01)
        return {"ok": True, "result": dict(result), "warnings": []}
    fn.calls, fn.cancels = calls, cancels
    if cancellable:
        fn.cancellable = True
    fn.lock = threading.Lock()
    return fn


NRPT = {"status": "문제", "title": "DNS 정책 규칙이 구글 주소 찾기를 막음", "root_cause_check": "C08",
        "cause": "DNS 정책 규칙(NRPT)이 .google.com을 10.255.255.1로 보냄", "evidence": ["C07", "C08"],
        "consequences": ["C07"], "fixable": True, "prescriptions": [], "explain": "규칙을 지우면 돼요."}


def test_ai_finds_cause_without_prescription_writes_guide():
    """X06(시험 세트 H3과 같은 종류): 규칙은 원인 미확인(P02·P22). AI가 NRPT를 짚었지만 고칠 처방이 없음
    → 엉뚱한 처방·초기화 질문·공유기 우회 대신 AI가 쓴 '직접 고치는 안내'로 끝"""
    asked, ev = [], []
    guide_in = []

    def guide_fn(findings, diag, history):
        guide_in.append(diag["title"])
        return {"title": "DNS 정책 규칙", "cause": diag["cause"], "evidence": ["C08 DNS 정책 규칙(NRPT) 1개"],
                "steps": ["PowerShell에서 Get-DnsClientNrptRule로 규칙 확인", "관리자가 만든 게 아니면 규칙 삭제"],
                "source": "ai"}
    rep = run_repair(run_all(sim="X06", save=False), backend=SimBackend("X06", delay=0),
                     emit=lambda k, v: ev.append(k), ai_fn=_ai_says(NRPT), confirm=lambda rx, why: asked.append(rx),
                     guide_fn=guide_fn)
    assert rep["outcome"] == "ai_guide" and rep["rounds"] == [] and asked == []
    assert rep["ai_guide"]["root"] == "C08" and len(rep["ai_guide"]["steps"]) == 2 and guide_in
    assert "auto_guide" in ev and rep["summary"].startswith("원인을 찾았어요")
    from modes import roam
    assert not roam.should_detour(rep, run_all(sim="X06", save=False).findings)


def test_ai_guide_needs_evidence_in_checks():
    """AI가 정상인 검사(C03)를 원인으로 대면 안내로 받지 않고 규칙대로 (근거 없는 판단으로 멈추지 않게)"""
    bad = dict(NRPT, root_cause_check="C03")
    rep = run_repair(run_all(sim="X06", save=False), backend=SimBackend("X06", delay=0), emit=lambda k, v: None,
                     ai_fn=_ai_says(bad), confirm=lambda rx, why: False)
    assert rep["outcome"] != "ai_guide" and rep["rounds"][0]["plan"] == ["P02"]
    # 같은 원인을 짚었는데 처방만 없으면 규칙 처방대로
    same = dict(NRPT, root_cause_check="C07")
    rep = run_repair(run_all(sim="X06", save=False), backend=SimBackend("X06", delay=0), emit=lambda k, v: None,
                     ai_fn=_ai_says(same), confirm=lambda rx, why: False)
    assert rep["outcome"] != "ai_guide"


def test_ai_guide_without_guide_fn_uses_ai_explanation():
    rep = run_repair(run_all(sim="X06", save=False), backend=SimBackend("X06", delay=0), emit=lambda k, v: None,
                     ai_fn=_ai_says(NRPT), confirm=lambda rx, why: False)
    g = rep["ai_guide"]
    assert rep["outcome"] == "ai_guide" and g["steps"] == ["규칙을 지우면 돼요."] and g["evidence"][0].startswith("C07")


def test_ai_thinks_ahead_while_rule_fix_runs_and_is_used_when_it_fails():
    """X07(DNS 응답 없음, 짐작·가벼운 처방 P02): 규칙 처방과 AI가 같이 출발 → P02가 안 들으면
    미리 따져 둔 AI 판단(P03)을 새로 묻지 않고 이어서 씀"""
    import time as _t
    dns = {"status": "문제", "title": "받은 DNS가 응답 안 함", "root_cause_check": "C06", "cause": "x",
           "evidence": ["C06"], "consequences": ["C07"], "fixable": True, "prescriptions": ["P02", "P03"], "explain": "x"}
    ai = _ai_says(dns, delay=0.3, cancellable=True)
    ev = []
    t0 = _t.monotonic()
    rep = run_repair(run_all(sim="X07", save=False), backend=FixOnly("X07", "P03"),
                     emit=lambda k, v: ev.append((k, v)), ai_fn=ai, confirm=lambda rx, why: False)
    types = [k for k, _ in ev]
    assert types.index("auto_ai_bg") < types.index("auto_round")
    assert len(ai.calls) == 1 and ai.calls[0] == []                      # AI는 한 번만, 시도 기록 없이 미리
    start = next(v for k, v in ev if k == "auto_ai_start")
    assert start["background"] is True
    assert [r["plan"] for r in rep["rounds"]] == [["P02"], ["P03"]]     # 미리 한 판단에서 그새 시도한 P02는 뺌
    assert rep["outcome"] == "resolved" and _t.monotonic() - t0 < 3


def test_ai_thinking_ahead_is_cancelled_when_rule_fix_works():
    """X02(IP 못 받음, 짐작·가벼운 처방 P03): P03이 바로 고치면 미리 돌던 AI를 멈춤 (CPU를 돌려줌)"""
    import time as _t
    ai = _ai_says({"status": "문제", "title": "x", "root_cause_check": "C03", "cause": "x", "evidence": [],
                   "consequences": [], "fixable": True, "prescriptions": ["P06"], "explain": "x"},
                  delay=5.0, cancellable=True)
    ev = []
    t0 = _t.monotonic()
    rep = run_repair(run_all(sim="X02", save=False), backend=SimBackend("X02", delay=0),
                     emit=lambda k, v: ev.append(k), ai_fn=ai, confirm=lambda rx, why: False)
    assert rep["outcome"] == "resolved" and rep["kept"][0]["rx"] == "P03"
    assert _t.monotonic() - t0 < 2 and ai.cancels and ai.cancels[0].is_set() and "auto_ai_cancel" in ev


def test_prescriptions_and_ai_probes_do_not_overlap():
    """처방(재연결 등)이 도는 동안 AI 추가 검사는 기다린다 (같은 잠금)"""
    import threading
    lock = threading.Lock()
    seen = []

    class Watch(SimBackend):
        def call(self, rx, action, args, chosen_by):
            seen.append(lock.locked())
            return super().call(rx, action, args, chosen_by)
    run_repair(run_all(sim="F01", save=False), backend=Watch("F01", delay=0), emit=lambda k, v: None, net_lock=lock)
    assert seen and all(seen)


def test_symptom_with_normal_checks_asks_ai():
    """검사가 모두 정상이어도 증상을 말했으면 AI가 한 번 따져 봄. 아무것도 못 찾으면 '정상' + AI 의견"""
    ai = _ai_says({"status": "정상", "title": "검사로는 이상 없음", "root_cause_check": "", "cause": "x",
                   "evidence": [], "consequences": [], "fixable": True, "prescriptions": [], "explain": "다시 시도해 보세요"})
    rep = run_repair(run_all(sim="F10", save=False), backend=SimBackend("F10", delay=0), emit=lambda k, v: None,
                     ai_fn=ai, symptom="유튜브만 안 열려요")
    assert len(ai.calls) == 1 and rep["outcome"] == "normal" and rep["ai_note"]["title"] == "검사로는 이상 없음"
    assert rep["symptom"] == "유튜브만 안 열려요"
    # 증상이 없으면 AI를 부르지 않음
    ai2 = _ai_says({})
    run_repair(run_all(sim="F10", save=False), backend=SimBackend("F10", delay=0), emit=lambda k, v: None, ai_fn=ai2)
    assert ai2.calls == []


def test_port_block_found_by_firewall_probe():
    """X07: 방화벽 규칙 자세히(추가 검사)가 53번 포트 차단 규칙을 찾으면 규칙이 확정 → P12 안내"""
    from checks.simulate import probe_runner
    from modes import probe
    run = run_all(sim="X07", save=False)
    assert rule_diagnosis(run.findings)["title"] == "DNS 서버 응답 없음"
    res = probe.run_probes(["firewall", "ports"], probe_runner("X07"), {f.id: f for f in run.findings}, run.context)
    txt = probe.results_text(res)
    assert "53번 포트" in txt and "DNS 포트(53)만 막힘" in txt
    d = rule_diagnosis(run.findings)
    assert d["title"] == "방화벽이 DNS(53번 포트)를 막음" and d["sure"] and d["prescriptions"] == ["P12"]
    from prescriptions.report import firewall_guide
    assert "NetDoc X07 block DNS UDP" in firewall_guide({f.id: f for f in run.findings})


def test_probes_continue_from_earlier_stage():
    """이어서 고른 검사는 앞 단계 결과를 다시 하지 않고 씀 (firewall은 앞에서 한 sites의 주소로 대조)"""
    from checks.simulate import probe_runner
    from modes import probe
    run = run_all(sim="X08", save=False)
    by = {f.id: f for f in run.findings}
    first = probe.run_probes(["sites"], probe_runner("X08"), by, run.context)
    assert [r["id"] for r in first] == ["sites", "firewall"]      # 연결 실패 + 차단 규칙 → 대조를 자동으로 붙임
    second = probe.run_probes(["firewall", "dns"], probe_runner("X08"), by, run.context, prior=first)
    assert [r["id"] for r in second] == ["dns"]
    d = rule_diagnosis(run.findings)
    assert d["title"] == "방화벽이 일부 사이트 주소를 막음" and d["status"] == "주의" and "www.youtube.com" in d["cause"]


def test_speed_with_nothing_to_try_says_wifi_signal_not_already_fast():
    """실제 PC 11/11: 공유기 한 대, 5GHz 신호 57~62%. 시도할 것이 없는데 '와이파이가 느려요(고칠 수 있음)'와
    '이미 충분히 빨라요'가 함께 나왔음 → PC 설정으로는 못 고친다고, 공유기 가까이 가라고"""
    class NoOtherAp(SimSpeedBackend):
        def scan(self):
            return {"ok": True, "bss": [], "current": {}}
    fs = {f.id: f for f in run_all(sim="F10", save=False).findings}
    fs["C02"].metrics["signal"] = 60
    fs["C10"].metrics["mimo"] = "No SMPS"           # MIMO 절전도 이미 꺼짐 → 시도할 것 없음
    rep = run_speed(list(fs.values()), backend=NoOtherAp("F10"), emit=lambda k, v: None)
    wifi = next(n for n in rep["bottlenecks"] if n["where"] == "wifi")
    assert rep["trials"] == [] and not wifi["fixable"] and "가까이" in wifi["text"]
    assert rep["summary"].startswith("PC 설정으로 더 빠르게 할 곳은 없어요")


def test_speed_measures_again_when_first_two_disagree():
    """처음 두 측정이 30% 넘게 다르면(실제 PC 11/11: 125 vs 48Mbps) 한 번 더 재서 가까운 두 값으로 흔들림을 잡음"""
    fs = run_all(sim="F25", save=False).findings
    ev = []
    rep = run_speed(fs, backend=SimSpeedBackend("F25", noise=0.4), emit=lambda k, v: ev.append((k, v)))
    labels = [m["label"] for m in rep["measurements"]]
    assert "처음 측정 3" in labels and rep["noise_pct"] < 30
    assert any(k == "speed_bottleneck" and v.get("retaken") for k, v in ev)


def test_symptom_keeps_only_named_sites_and_no_probes_for_slow():
    import json as _json
    from ai.netdoc import read_symptom

    class C:
        def chat_custom(self, system, content, schema):
            return {"message": {"content": _json.dumps({"mode": "B", "probes": ["sites"], "sites": ["유튜브", "구글"],
                                                        "why": "느리다고 함"}, ensure_ascii=False)}}
    s = read_symptom("문제없긴한데 더 빠르게 못해?", "sites: x", ["sites"], C())
    assert s["mode"] == "B" and s["probes"] == [] and s["sites"] == []
    s = read_symptom("유튜브가 느려요", "sites: x", ["sites"], C())
    assert s["sites"] == ["유튜브"]


def test_speed_reports_busy_channel_from_fresh_scan():
    """B: 새로 스캔한 주변 공유기로 채널 혼잡을 봄 → 느린 곳에 '같은 채널 n대' (공유기 채널은 PC에서 못 바꿈)"""
    import json
    from pathlib import Path
    crowd = json.loads((Path(__file__).parent / "fixtures" / "real_crowd" / "school_5g.json").read_text(encoding="utf-8"))

    class Crowded(SimSpeedBackend):
        def scan(self):
            return dict(crowd, scanned=True)
    fs = {f.id: f for f in run_all(sim="F10", save=False).findings}
    fs["C02"].metrics.update(bssid="44:1e:98:48:c4:fc", band="5GHz", channel=161)
    ev = []
    rep = run_speed(list(fs.values()), backend=Crowded("F10"), emit=lambda k, v: ev.append((k, v)))
    ch = [n for n in rep["bottlenecks"] if n["where"] == "channel"]
    assert ch and not ch[0]["fixable"] and "5대" in ch[0]["text"]
    assert next(v for k, v in ev if k == "speed_bottleneck")["crowd"]["level"] == "busy"


# ---------------------------------------------------------------- 안양대 모드: 학교 사이트 vs 바깥 사이트
def _school(sid):
    from checks.simulate import probe_runner
    from modes import school
    run = run_all(sim=sid, save=False)
    fs = {f.id: f for f in run.findings}
    return school.judge(school.collect(probe_runner(sid), fs), fs)


def test_school_compare_tells_where_the_problem_is():
    assert _school("F10")["kind"] == "all_ok"
    v = _school("S01")                                  # 바깥은 되는데 학교만 시간 초과 → 학교 서버 문제
    assert v["kind"] == "school_down" and v["school_ok"] == 0 and v["outside_ok"] and "이 PC 문제가 아니에요" in v["cause"]
    v = _school("S02")                                  # 받은 DNS만 학교 주소를 못 찾음, 공용 DNS는 찾음 → P19
    assert v["kind"] == "school_dns" and v["rx"] == ["P19"]
    v = _school("S03")                                  # 포털만 503
    assert v["kind"] == "school_partial" and v["title"] == "포털만 안 열려요"


def test_school_mode_fixes_dns_and_keeps_only_if_school_sites_open():
    from checks.simulate import probe_runner
    from modes import school
    from prescriptions.engine import SimBackend
    run = run_all(sim="S02", save=False)
    b = SimBackend("S02", delay=0)
    ev = []
    rep = school.run_school(run.findings, get_runner=lambda: probe_runner("F10" if b.fixed else "S02"), backend=b,
                            emit=lambda k, v: ev.append(k))
    assert rep["fix"]["result"] == "kept" and rep["after"]["kind"] == "all_ok" and rep["summary"].startswith("고쳤어요")
    # 공용 DNS로 바꿔도 안 열리면 되돌림
    b2 = SimBackend("S02", delay=0)
    b2.fixed = False
    rep = school.run_school(run.findings, get_runner=lambda: probe_runner("S02"), backend=b2, emit=lambda k, v: None)
    assert rep["fix"]["result"] == "reverted" and any(a["args"]["Action"] == "restore" for a in b2.audit)
