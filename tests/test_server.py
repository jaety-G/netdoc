"""서버: 고장 고치기·속도 개선 흐름(SSE), 127.0.0.1 전용 보호."""
import json

import pytest
from fastapi.testclient import TestClient

from server.main import create_app
from storage import Store
from tests.fakes import FakeLLM

BASE = "http://127.0.0.1:8765"
H = {"X-NetDoc": "1"}


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setattr("server.orchestrator.SIM_DELAY_SEC", 0)
    monkeypatch.setattr("netdoc_paths.DATA", tmp_path)          # 자동 모드 결과(auto/*.json)를 저장소에 남기지 않게

    def _make(llm=None):
        app = create_app(store=Store(tmp_path / "t.db"), llm=llm or FakeLLM(), runs_dir=tmp_path / "runs",
                         warmup=False)
        return TestClient(app, base_url=BASE)
    return _make


def events(client, job_id):
    out = []
    with client.stream("GET", f"/api/jobs/{job_id}/events") as r:
        etype = None
        for line in r.iter_lines():
            if line.startswith("event: "):
                etype = line[7:]
            elif line.startswith("data: "):
                out.append((etype, json.loads(line[6:])["data"]))
    return out


class _Started:
    """옛 /api/auto 응답 모양 (12/2: 화면이 안 쓰는 API를 지움. 고장 고치기·속도 개선은 채팅이 orchestrator를 바로 부름)"""
    status_code, text = 200, ""

    def __init__(self, job_id):
        self._j = {"job_id": job_id}

    def json(self):
        return self._j


def post_auto(client, body):
    b = {"auto": "A", "mode": "sim", "use_llm": True} | body
    return _Started(client.app.state.orch.start_auto(b["auto"], b["mode"], b.get("sim"), b["use_llm"]).id)












def test_busy_refuses_second_job(make):
    from server.orchestrator import Busy
    c = make(FakeLLM(delay=0.5))
    r1 = post_auto(c, {"sim": "F01"})
    with pytest.raises(Busy):
        post_auto(c, {"sim": "F02"})
    events(c, r1.json()["job_id"])


def test_reconnect_with_last_event_id(make):
    c = make()
    job = post_auto(c, {"sim": "F01", "use_llm": False}).json()["job_id"]
    events(c, job)
    with c.stream("GET", f"/api/jobs/{job}/events", headers={"Last-Event-ID": "12"}) as r:
        ids = [int(line[4:]) for line in r.iter_lines() if line.startswith("id: ")]
    assert ids and ids[0] == 13


def test_security_host_and_csrf(make):
    c = make()
    assert c.get("/api/status").status_code == 200
    assert c.get("/api/status", headers={"Host": "evil.example:8765"}).status_code == 403   # DNS 리바인딩
    assert c.post("/api/assist/chat", json={"text": "안녕"}).status_code == 403                 # 헤더 없음
    assert c.post("/api/assist/chat", json={"text": "안녕"},
                  headers=H | {"Origin": "http://evil.example"}).status_code == 403           # 다른 사이트




def test_pages_served(make):
    c = make()
    home = c.get("/").text
    # 11/25: 탭 없이 왼쪽 대화 + 오른쪽 실시간 모니터. 고치기는 말로 ('인터넷이 안 돼'), 진행은 오른쪽 종이
    assert 'id="composer"' in home and 'id="trace"' in home and 'id="session"' in home
    assert 'id="tab-fix"' not in home and 'data-auto=' not in home and 'id="campus-form"' not in home
    assert c.get("/static/app.js").status_code == 200
    assert c.get("/api/catalog").json()["P13"]["kind"] == "report"


def test_auto_repair_one_button(make, monkeypatch):
    """버튼 하나(자동 모드 A): 검사 → 처방 자동 적용 → 재검사까지, 승인 요청 없이 끝남"""
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    c = make()
    r = post_auto(c, {"auto": "A", "mode": "sim", "sim": "F01"})
    assert r.status_code == 200, r.text
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    assert types[0] == "start" and "auto_round" in types and "confirm_request" not in types
    rep = ev[-1][1]["report"]["repair"]
    assert ev[-1][0] == "done" and rep["outcome"] == "resolved" and rep["kept"][0]["rx"] == "P01"
    assert "last_run" not in rep and ev[-1][1]["report"]["speed"] is None


def test_auto_speed_one_button(make, monkeypatch):
    """속도 개선(B): 고장이 없으면 바로 속도 측정 → 시도 → 남김/되돌림"""
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    c = make()
    r = post_auto(c, {"auto": "B", "mode": "sim", "sim": "F25"})
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    assert "auto_round" not in types and "speed_plan" in types and types.count("speed_try") == 3   # 공유기 2 + P10
    rep = ev[-1][1]["report"]
    assert rep["repair"] is None and [t["rx"] for t in rep["speed"]["kept"]] == ["P24"]


def test_auto_speed_repairs_first_when_broken(make, monkeypatch):
    """B를 눌렀는데 DNS가 고장(F01) → A로 먼저 고친 뒤 속도 측정"""
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    c = make()
    r = post_auto(c, {"auto": "B", "mode": "sim", "sim": "F01"})
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    assert types.index("auto_round") < types.index("speed_start")
    rep = ev[-1][1]["report"]
    assert rep["repair"]["outcome"] == "resolved" and rep["speed"] is not None


def test_auto_speed_runs_when_only_ping_loses(make, monkeypatch):
    """B: 외부 ping만 6% 손실이고 웹은 정상(X05, 학교 실제 PC) → '인터넷 연결 안 됨'으로 건너뛰지 않고 속도를 잰다"""
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    monkeypatch.setattr("modes.roam.SETTLE_SEC", 0, raising=False)
    c = make()
    r = post_auto(c, {"auto": "B", "mode": "sim", "sim": "X05"})
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    assert ev[-1][0] == "done", ev[-1]
    assert "speed_skip" not in types and "speed_start" in types
    assert ev[-1][1]["report"]["speed"] is not None
    # 웹은 되고 PC로 고칠 것도 없으니 연결 복구·공유기 우회를 건너뛰고 바로 속도로 (11/9: 이것 때문에 5분 33초)
    assert ev[-1][1]["report"]["repair"] is None
    assert "auto_round" not in types and "auto_detour_start" not in types


def test_auto_rejects_unknown_mode_and_missing_answer(make):
    c = make()
    with pytest.raises(ValueError):
        post_auto(c, {"auto": "Z", "sim": "F01"})
    assert c.post("/api/jobs/nope/answer", json={"key": "P22-1", "yes": True}, headers=H).status_code == 404


def test_job_ask_waits_for_answer_and_defaults_to_no():
    import threading
    from server.orchestrator import Job
    j = Job({})
    got = {}
    t = threading.Thread(target=lambda: got.update(a=j.ask("P22-1", {"rx": "P22"}, timeout=5)))
    t.start()
    for _ in range(100):
        if any(e["type"] == "confirm_request" for e in j.events):
            break
        threading.Event().wait(0.01)
    assert j.answer("P22-1", True) and (t.join() or got["a"] is True)
    assert j.ask("P23-2", {"rx": "P23"}, timeout=0.05) is False     # 답이 없으면 하지 않음


def test_screen_files_and_number_font_are_served(make):
    """화면: 고치는 중 진행(monitor)과 실시간 모니터(vitals), 한글 글꼴(IBM Plex Sans KR)은 web/fonts에 포함 (오프라인)"""
    c = make()
    html = c.get("/").text
    assert 'id="monitor"' in html and 'id="vitals"' in html
    r = c.get("/static/fonts/plex-sans-kr-400.woff2")
    assert r.status_code == 200 and len(r.content) > 10000
    for name in ("style.css", "chat.css"):
        assert c.get(f"/static/{name}").status_code == 200


def test_auto_repair_ai_deep_check_beats_rule(make, monkeypatch):
    """F28(방화벽이 구글 주소만 막음): 규칙은 원인 미확인(P02·P22). AI가 추가 검사(사이트별 연결·방화벽 규칙)를 골라
    실행 → 그 결과로 방화벽 안내(P12)만 고름 → 설정을 바꾸지 않고, 초기화(P22)는 묻지도 않음"""
    import json as _json
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)

    class Deep(FakeLLM):
        def chat_custom(self, system, content, schema):
            self.calls.append(content)
            return {"message": {"content": _json.dumps({"hypotheses": ["방화벽이 일부 주소를 막음", "DNS 이상"],
                                                         "probes": ["sites", "firewall"], "why": "구글만 실패"})}}

        def chat(self, content, num_predict=None):
            self.calls.append(content)
            ok = "규칙 'NetDoc F28 block Google addresses'" in content
            r = {"status": "문제", "title": "방화벽이 구글 주소를 막음" if ok else "원인 미확인",
                 "root_cause_check": "C08" if ok else "C07", "cause": "x", "evidence": ["C07", "C08"],
                 "consequences": [], "fixable": True, "prescriptions": ["P12"] if ok else ["P22"], "explain": "x"}
            return {"message": {"content": _json.dumps(r, ensure_ascii=False)}}
    llm = Deep()
    c = make(llm)
    r = post_auto(c, {"auto": "A", "mode": "sim", "sim": "F28"})
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    assert types.index("auto_probe_plan") < types.index("auto_probe") < types.index("auto_round")
    probes = next(d for t, d in ev if t == "auto_probe")["results"]
    assert [p["id"] for p in probes] == ["sites", "firewall"]
    assert "confirm_request" not in types
    rep = ev[-1][1]["report"]["repair"]
    assert rep["rounds"][0]["plan"] == ["P12"] and rep["outcome"] == "guide" and rep["kept"] == []
    assert "NetDoc F28 block Google addresses" in rep["guides"][0]["text"]
    # 추가 검사가 확실한 사실을 찾아 규칙 진단이 확정 → 두 번째 AI 판단은 건너뜀 (실제 PC에서 AI가 MTU로 오판, 150초)
    assert "auto_probe_decided" in types and len(llm.calls) == 1
    assert rep["rounds"][0]["title"] == "방화벽이 일부 사이트 주소를 막음"




def test_auto_repair_detours_through_other_ap(make, monkeypatch):
    """화면 버튼 A: 공유기 너머 문제(F09)를 못 고치면 다른 공유기로 우회. 시뮬레이션 기본값은 지금 공유기도 되므로 그대로 둠"""
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    monkeypatch.setattr("modes.roam.SETTLE_SEC", 0)
    c = make()
    r = post_auto(c, {"auto": "A", "mode": "sim", "sim": "F09", "use_llm": False})
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    assert "auto_detour_start" in types and "roam_start" in types
    rep = ev[-1][1]["report"]["repair"]
    assert rep["detour"]["moved"] is False and rep["outcome"] != "detour"


# ---------------------------------------------------------------- AI 활용 (11/11)
class Scripted(FakeLLM):
    """지시문(system)마다 정해 둔 답을 주는 가짜 AI: 추가 검사 고르기·이어 가기·안내 쓰기"""
    def __init__(self, probe=None, follow=None, guide=None, diag=None):
        super().__init__()
        self.probe, self.follow, self.guide, self.diag = probe, follow, guide, diag
        self.kinds = []

    def chat_custom(self, system, content, schema):
        import json as _json
        from ai import netdoc
        table = {netdoc.PROBE_SYSTEM: ("probe", self.probe), netdoc.FOLLOWUP_SYSTEM: ("follow", self.follow),
                 netdoc.GUIDE_SYSTEM: ("guide", self.guide)}
        kind, ans = table.get(system, ("other", None))
        self.kinds.append(kind)
        if ans is None:
            raise RuntimeError(f"답 없음: {kind}")
        self.calls.append(content)
        return {"message": {"content": _json.dumps(ans, ensure_ascii=False)}}

    def chat(self, content, num_predict=None):
        import json as _json
        self.kinds.append("diagnose")
        self.calls.append(content)
        return {"message": {"content": _json.dumps(self.diag, ensure_ascii=False)}}


def test_auto_ai_keeps_probing_until_it_finds_the_rule(make, monkeypatch):
    """X07(방화벽이 DNS 포트만 막음, 시험 세트 H2와 같은 종류): AI가 처음 고른 검사(사이트별·DNS 비교)로는 '모든 DNS 실패'까지만
    → 결과를 보고 방화벽 규칙·포트별 연결을 이어서 고름 → 53번 포트 차단 규칙이 나와 규칙이 확정 → P12 안내 (설정은 안 바꿈)"""
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    llm = Scripted(probe={"hypotheses": ["DNS 서버 고장", "방화벽이 DNS를 막음"], "probes": ["sites", "dns"], "why": "주소 찾기 실패"},
                   follow={"done": False, "probes": ["firewall", "ports"], "finding": "공용 DNS도 모두 실패"},
                   diag={"status": "문제", "title": "x", "root_cause_check": "C06", "cause": "x", "evidence": ["C06"],
                         "consequences": [], "fixable": True, "prescriptions": ["P02"], "explain": "x"})
    c = make(llm)
    r = post_auto(c, {"auto": "A", "mode": "sim", "sim": "X07"})
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    stages = [d["stage"] for t, d in ev if t == "auto_probe"]
    assert stages == [1, 2] and "auto_probe_followup" in types and "auto_probe_decided" in types
    follow = next(d for t, d in ev if t == "auto_probe_followup")
    assert follow["probes"] == ["firewall", "ports"] and follow["finding"]
    rep = ev[-1][1]["report"]["repair"]
    assert rep["rounds"][-1]["plan"] == ["P12"] and rep["outcome"] == "guide"
    assert "NetDoc X07 block DNS" in rep["guides"][0]["text"]
    assert "diagnose" not in llm.kinds            # 사실이 나와 두 번째 AI 판단은 건너뜀


def test_auto_ai_writes_guide_when_no_prescription(make, monkeypatch):
    """X06(DNS 정책 NRPT, 시험 세트 H3과 같은 종류): AI가 원인을 짚었는데 처방이 없음 → AI가 안내를 씀.
    초기화(P22)를 묻지 않고, 다른 공유기로 우회하지도 않음"""
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    llm = Scripted(probe={"hypotheses": ["DNS 정책", "방화벽"], "probes": ["sites", "dns"], "why": "구글만 실패"},
                   follow={"done": True, "probes": [], "finding": "구글만 주소 찾기 실패, 공용 DNS는 정상"},
                   guide={"title": "DNS 정책 규칙이 구글을 막음", "cause": "NRPT가 .google.com을 없는 DNS로 보냄",
                          "evidence": ["C08 DNS 정책 규칙(NRPT) 1개: .google.com → 10.255.255.1"],
                          "steps": ["PowerShell(관리자)에서 Get-DnsClientNrptRule 실행", "만든 적 없는 규칙이면 지움",
                                    "네트워크를 초기화합니다"]},
                   diag={"status": "문제", "title": "DNS 정책 규칙", "root_cause_check": "C08", "cause": "NRPT",
                         "evidence": ["C08"], "consequences": ["C07"], "fixable": True, "prescriptions": [],
                         "explain": "x"})
    c = make(llm)
    r = post_auto(c, {"auto": "A", "mode": "sim", "sim": "X06"})
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    rep = ev[-1][1]["report"]["repair"]
    assert rep["outcome"] == "ai_guide" and "confirm_request" not in types and "auto_detour_start" not in types
    g = rep["ai_guide"]
    assert g["title"] == "DNS 정책 규칙이 구글을 막음" and len(g["steps"]) == 2      # 초기화 단계는 걸러 냄
    assert g["dropped"] == ["네트워크를 초기화합니다"]
    assert llm.kinds.index("diagnose") < llm.kinds.index("guide")












def test_cancel_before_any_change_stops_right_away(make, monkeypatch):
    """취소 버튼: 검사 중(설정을 바꾸기 전)이면 바로 멈추고 처방은 하지 않음"""
    monkeypatch.setattr("server.orchestrator.SIM_DELAY_SEC", 0.2)
    c = make()
    jid = post_auto(c, {"mode": "sim", "sim": "F05", "auto": "A", "use_llm": False}).json()["job_id"]
    r = c.post(f"/api/jobs/{jid}/cancel", headers=H).json()
    assert r["ok"] and r["changing"] is False
    types = [t for t, _ in events(c, jid)]
    assert "cancelled" in types and "done" not in types and "apply_start" not in types and "rx" not in types
    assert c.post("/api/jobs/nope/cancel", headers=H).status_code == 404


def test_cancel_while_changing_finishes_the_step_then_skips_the_rest(tmp_path, monkeypatch):
    """설정을 바꾸기 시작한 뒤에는 끊지 않음: 이벤트로 멈추지 않고, 남은 처방은 '취소해서 하지 않음'"""
    import threading
    import netdoc_cancel
    import netdoc_paths
    from checks.diagnose import rule_diagnosis
    from checks.runner import run_all
    from prescriptions.engine import SimBackend, execute
    from server.orchestrator import Job
    monkeypatch.setattr(netdoc_paths, "DATA", tmp_path)
    job = Job({})
    job.emit("apply_start", {})
    job.cancel()
    job.emit("rx", {})                       # 바꾸는 중에는 던지지 않음
    run = run_all(sim="F01", save=False)
    d = rule_diagnosis(run.findings)
    ev = threading.Event()
    ev.set()
    netdoc_cancel.bind(ev)
    try:
        out = execute(["P02", "P01"], run_id="r1", findings=run.findings, final=d | {"rule": d},
                      backend=SimBackend("F01", delay=0), emit=job.emit)
    finally:
        netdoc_cancel.bind(None)
    assert [(s["rx"], s["status"], s["message"]) for s in out["steps"]] == [
        ("P02", "skipped", "취소해서 하지 않음"), ("P01", "skipped", "취소해서 하지 않음")]
    assert out["compare"]["rechecked"] is False


def test_cancel_before_change_raises_once_and_done_says_cancelled():
    from netdoc_cancel import JobCancelled
    from server.orchestrator import Job
    job = Job({})
    job.cancel()
    with pytest.raises(JobCancelled):
        job.emit("check", {})
    job.emit("auto_ai_cancel", {})           # 뒷정리에서 내는 이벤트는 기록됨
    job.emit("done", {"kind": "auto"})
    assert job.events[-1]["data"]["cancelled"] is True
