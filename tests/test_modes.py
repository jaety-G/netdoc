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


def test_unsure_rule_lets_ai_choose_first():
    """무선 손실(짐작): AI가 고른 처방을 규칙 처방보다 먼저 시도"""
    rep, ev = go("F07", ai=fake_ai([["P09"]]))
    assert rep["rounds"][0]["source"] == "ai" and rep["rounds"][0]["plan"][0] == "P09"
    assert rep["outcome"] == "resolved" and "auto_ai_start" in ev


def test_failed_round_goes_back_to_ai_with_history():
    """1라운드 처방(P10·P09)이 모두 효과 없음 → 되돌림 → 시도 기록을 받은 AI가 P06을 골라 2라운드에서 고침"""
    ai = fake_ai([["P10"], ["P06"]])
    rep, _ = go("F07", backend=FixOnly("F07", "P06"), ai=ai)
    assert [r["plan"] for r in rep["rounds"]] == [["P10", "P09"], ["P06"]]
    assert {r["rx"] for r in rep["reverted"]} == {"P10", "P09"}
    assert rep["outcome"] == "resolved" and rep["kept"][0]["rx"] == "P06"
    assert ai.calls[0] == [] and {h["rx"] for h in ai.calls[1]} == {"P10", "P09"}


def test_no_ai_stops_when_rule_has_nothing_new():
    rep, _ = go("F07", backend=FixOnly("F07", "P06"))
    assert rep["outcome"] == "no_more" and len(rep["rounds"]) == 1
    assert rep["summary"].startswith("아직 해결하지 못했어요")


def test_irreversible_reset_needs_permission():
    """공유기 너머 문제(짐작): AI가 P22(초기화)를 골라도 허락이 없으면 하지 않고 신고서만 만든다"""
    asked = []
    rep, ev = go("F09", ai=fake_ai([["P22", "P13"]]), confirm=lambda rx, why: asked.append(rx) or False)
    assert asked == ["P22"] and "auto_confirm" in ev
    assert all(s["rx"] != "P22" for r in rep["rounds"] for s in r["steps"])
    assert rep["outcome"] == "guide" and rep["guides"][0]["rx"] == "P13"


def test_plan_puts_workarounds_last_and_skips_tried():
    rule = {"prescriptions": ["P19", "P13"]}
    ai = {"ok": True, "result": {"prescriptions": ["P22", "P02"]}}
    plan, source, chosen = make_plan(rule, ai, {"P02"}, use_ai=True)
    assert plan == ["P13", "P22", "P19"] and source == "ai" and chosen["P22"] == "ai" and chosen["P13"] == "rule"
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
    """약한 공유기(F25): P24로 40 → 104Mbps는 남기고, 효과 없는 MIMO 절전 끄기는 되돌림"""
    rep, ev = speed("F25")
    assert [t["rx"] for t in rep["trials"]] == ["P24", "P10"]
    assert [t["rx"] for t in rep["kept"]] == ["P24"] and [t["rx"] for t in rep["reverted"]] == ["P10"]
    assert rep["before"]["down_mbps"] == 40.0 and rep["after"]["down_mbps"] == 104.0
    assert rep["summary"].startswith("빨라졌어요: 40 → 104Mbps")
    assert ev[0] == "speed_measure" or "speed_start" in ev
    assert any(n["where"] == "wifi" for n in rep["bottlenecks"])


def test_speed_normal_pc_reverts_everything():
    rep, _ = speed("F10", base=600)
    assert rep["kept"] == [] and rep["summary"] == "이미 이 PC가 낼 수 있는 속도에 가까워요."
    # 와이파이 연결은 1201Mbps인데 40Mbps → 회선 한계라 PC로는 못 고친다고 알려 줌
    rep, _ = speed("F10")
    assert rep["kept"] == [] and rep["summary"].startswith("PC 쪽에서는 더 빠르게 할 곳을 찾지 못했어요")
    assert rep["bottlenecks"][0]["where"] == "line"


def test_speed_small_gain_inside_noise_is_reverted():
    """측정이 ±10% 흔들리는 망에서 5% 나아진 건 우연일 수 있어 되돌림"""
    rep, _ = speed("F07", effects={"P09": 1.05, "P10": 1.0}, noise=0.1)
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
    rep, _ = speed("F25", plan_fn=plan_fn)
    assert calls == [["P24", "P10"]] and rep["plan"]["order"] == ["P10", "P24"] and rep["plan"]["source"] == "ai"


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
    assert rep["trials"][0]["rx"] == "P25" and rep["kept"][0]["rx"] == "P25"
    assert next(t for t in rep["trials"] if t["rx"] == "P09")["result"] == "skipped"   # 이미 5GHz라 필요 없음
    assert any("5GHz 와이파이" in n["text"] for n in rep["bottlenecks"])
