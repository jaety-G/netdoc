"""서버: 진단 전체 흐름(SSE), 127.0.0.1 전용 보호, 기록 저장."""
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


def run_sim(client, sim, use_llm=True):
    r = client.post("/api/diagnose", json={"mode": "sim", "sim": sim, "use_llm": use_llm}, headers=H)
    assert r.status_code == 200, r.text
    return events(client, r.json()["job_id"])


def test_full_flow_with_ai(make):
    c = make()
    ev = run_sim(c, "F01")
    types = [t for t, _ in ev]
    assert types[0] == "start" and types.count("check") == 10
    assert types.index("rule") < types.index("ai_start") < types.index("ai") < types.index("done")
    final = ev[-1][1]
    assert final["title"] == "DNS 설정 오류" and final["prescriptions_source"] == "ai"
    assert final["ai"]["agree_root"] is True
    runs = c.get("/api/runs").json()
    assert runs[0]["title"] == "DNS 설정 오류" and runs[0]["used_ai"] is True
    detail = c.get(f"/api/runs/{final['run_id']}").json()
    assert [d["source"] for d in detail["diagnoses"]] == ["rule", "llm", "final"]
    assert len(detail["findings"]) == 10


def test_llm_failure_falls_back_to_rule(make):
    c = make(FakeLLM(["x", "y", "z"]))
    ev = run_sim(c, "F03")
    types = [t for t, _ in ev]
    assert "ai_fail" in types
    final = ev[-1][1]
    assert final["ai"] is None and final["prescriptions"] == ["P05"] and final["prescriptions_source"] == "rule"


def test_ollama_off(make):
    c = make(FakeLLM(running=False))
    ev = run_sim(c, "F07")
    assert ("ai_fail" in [t for t, _ in ev]) and ev[-1][1]["prescriptions"] == ["P09", "P10"]
    assert c.get("/api/status").json()["ai"]["state"] == "off"


def test_normal_skips_ai(make):
    llm = FakeLLM()
    c = make(llm)
    ev = run_sim(c, "F10")
    assert "ai_skip" in [t for t, _ in ev] and llm.calls == []
    assert ev[-1][1]["title"] == "이상 없음"


def test_rule_only_mode(make):
    llm = FakeLLM()
    c = make(llm)
    ev = run_sim(c, "F09", use_llm=False)
    assert llm.calls == [] and ev[-1][1]["prescriptions"] == ["P13"]


def test_busy_returns_409(make):
    c = make(FakeLLM(delay=0.5))
    r1 = c.post("/api/diagnose", json={"mode": "sim", "sim": "F01"}, headers=H)
    r2 = c.post("/api/diagnose", json={"mode": "sim", "sim": "F02"}, headers=H)
    assert r2.status_code == 409 and r2.json()["detail"]["job_id"] == r1.json()["job_id"]
    events(c, r1.json()["job_id"])


def test_reconnect_with_last_event_id(make):
    c = make()
    job = c.post("/api/diagnose", json={"mode": "sim", "sim": "F01"}, headers=H).json()["job_id"]
    events(c, job)
    with c.stream("GET", f"/api/jobs/{job}/events", headers={"Last-Event-ID": "12"}) as r:
        ids = [int(line[4:]) for line in r.iter_lines() if line.startswith("id: ")]
    assert ids and ids[0] == 13


def test_security_host_and_csrf(make):
    c = make()
    assert c.get("/api/status").status_code == 200
    assert c.get("/api/status", headers={"Host": "evil.example:8765"}).status_code == 403   # DNS 리바인딩
    body = {"mode": "sim", "sim": "F01"}
    assert c.post("/api/diagnose", json=body).status_code == 403                            # 헤더 없음
    assert c.post("/api/diagnose", json=body,
                  headers=H | {"Origin": "http://evil.example"}).status_code == 403           # 다른 사이트
    assert c.post("/api/diagnose", json={"mode": "sim", "sim": "F99"}, headers=H).status_code == 400


def test_live_rejected_off_windows(make):
    import sys
    if sys.platform == "win32":
        pytest.skip("Windows에서는 실제 검사가 됨")
    c = make()
    assert c.post("/api/diagnose", json={"mode": "live"}, headers=H).status_code == 400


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
    r = c.post("/api/auto", json={"auto": "A", "mode": "sim", "sim": "F01"}, headers=H)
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
    r = c.post("/api/auto", json={"auto": "B", "mode": "sim", "sim": "F25"}, headers=H)
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    assert "auto_round" not in types and "speed_plan" in types and types.count("speed_try") == 3   # 공유기 2 + P10
    rep = ev[-1][1]["report"]
    assert rep["repair"] is None and [t["rx"] for t in rep["speed"]["kept"]] == ["P24"]


def test_auto_speed_repairs_first_when_broken(make, monkeypatch):
    """B를 눌렀는데 DNS가 고장(F01) → A로 먼저 고친 뒤 속도 측정"""
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    c = make()
    r = c.post("/api/auto", json={"auto": "B", "mode": "sim", "sim": "F01"}, headers=H)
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
    r = c.post("/api/auto", json={"auto": "B", "mode": "sim", "sim": "X05"}, headers=H)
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
    assert c.post("/api/auto", json={"auto": "Z", "mode": "sim", "sim": "F01"}, headers=H).status_code == 400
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
    assert "speed.cloudflare.com" in html          # 밖으로 나가는 통신은 속도 측정뿐이라고 화면에 밝힘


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
    r = c.post("/api/auto", json={"auto": "A", "mode": "sim", "sim": "F28"}, headers=H)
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


def test_auto_roam_experimental_mode(make, monkeypatch):
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    monkeypatch.setattr("modes.roam.SETTLE_SEC", 0)
    c = make()
    r = c.post("/api/auto", json={"auto": "D", "mode": "sim", "sim": "F25"}, headers=H)
    assert r.status_code == 200, r.text
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    assert "roam_start" in types and types.count("roam_try") == 2 and ev[-1][0] == "done"
    rep = ev[-1][1]["report"]
    assert rep["mode"] == "D" and rep["roam"]["trials"] and rep["repair"] is None


def test_auto_repair_detours_through_other_ap(make, monkeypatch):
    """화면 버튼 A: 공유기 너머 문제(F09)를 못 고치면 다른 공유기로 우회. 시뮬레이션 기본값은 지금 공유기도 되므로 그대로 둠"""
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    monkeypatch.setattr("modes.roam.SETTLE_SEC", 0)
    c = make()
    r = c.post("/api/auto", json={"auto": "A", "mode": "sim", "sim": "F09", "use_llm": False}, headers=H)
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    assert "auto_detour_start" in types and "roam_start" in types
    rep = ev[-1][1]["report"]["repair"]
    assert rep["detour"]["moved"] is False and rep["outcome"] != "detour"


# ---------------------------------------------------------------- AI 활용 (11/11)
class Scripted(FakeLLM):
    """지시문(system)마다 정해 둔 답을 주는 가짜 AI: 추가 검사 고르기·이어 가기·안내 쓰기·증상 읽기"""
    def __init__(self, probe=None, follow=None, guide=None, symptom=None, diag=None):
        super().__init__()
        self.probe, self.follow, self.guide, self.symptom, self.diag = probe, follow, guide, symptom, diag
        self.kinds = []

    def chat_custom(self, system, content, schema):
        import json as _json
        from ai import netdoc
        table = {netdoc.PROBE_SYSTEM: ("probe", self.probe), netdoc.FOLLOWUP_SYSTEM: ("follow", self.follow),
                 netdoc.GUIDE_SYSTEM: ("guide", self.guide), netdoc.SYMPTOM_SYSTEM: ("symptom", self.symptom)}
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
    r = c.post("/api/auto", json={"auto": "A", "mode": "sim", "sim": "X07"}, headers=H)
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
    r = c.post("/api/auto", json={"auto": "A", "mode": "sim", "sim": "X06"}, headers=H)
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    rep = ev[-1][1]["report"]["repair"]
    assert rep["outcome"] == "ai_guide" and "confirm_request" not in types and "auto_detour_start" not in types
    g = rep["ai_guide"]
    assert g["title"] == "DNS 정책 규칙이 구글을 막음" and len(g["steps"]) == 2      # 초기화 단계는 걸러 냄
    assert g["dropped"] == ["네트워크를 초기화합니다"]
    assert llm.kinds.index("diagnose") < llm.kinds.index("guide")


def test_auto_symptom_lets_ai_pick_mode_and_find_site_block(make, monkeypatch):
    """한 줄 증상 '유튜브만 안 열려요'(X08: 검사 10가지는 정상): AI가 연결 복구(A)와 사이트별 연결 검사를 고름
    → 방화벽이 유튜브 주소를 막는 규칙을 찾아 안내"""
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    llm = Scripted(symptom={"mode": "A", "probes": ["sites"], "sites": ["유튜브"], "why": "한 사이트만 안 됨"},
                   probe={"hypotheses": ["방화벽", "DNS"], "probes": ["dns"], "why": "x"},
                   follow={"done": True, "probes": [], "finding": "x"},
                   diag={"status": "정상", "title": "x", "root_cause_check": "", "cause": "x", "evidence": [],
                         "consequences": [], "fixable": True, "prescriptions": [], "explain": "x"})
    c = make(llm)
    r = c.post("/api/auto", json={"auto": "auto", "mode": "sim", "sim": "X08", "symptom": "유튜브만 안 열려요"}, headers=H)
    ev = events(c, r.json()["job_id"])
    sym = next(d for t, d in ev if t == "auto_symptom")
    assert sym["mode"] == "A" and sym["source"] == "ai" and sym["probes"] == ["sites"]
    probes = next(d for t, d in ev if t == "auto_probe")["results"]
    assert probes[0]["id"] == "sites" and "firewall" in [p["id"] for p in probes]
    rep = ev[-1][1]["report"]["repair"]
    assert rep["outcome"] == "guide" and rep["rounds"][0]["plan"] == ["P12"]
    assert "NetDoc X08 block YouTube" in rep["guides"][0]["text"] and rep["symptom"] == "유튜브만 안 열려요"
    # 증상이 AI 입력에 들어감
    assert any("유튜브만 안 열려요" in x for x in llm.calls)


def test_auto_symptom_without_ai_uses_words(make, monkeypatch):
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    c = make()
    r = c.post("/api/auto", json={"auto": "auto", "mode": "sim", "sim": "F25", "symptom": "유튜브가 자꾸 버퍼링 걸리고 느려요",
                                  "use_llm": False}, headers=H)
    ev = events(c, r.json()["job_id"])
    sym = next(d for t, d in ev if t == "auto_symptom")
    assert sym["mode"] == "B" and sym["source"] == "rule"
    assert ev[-1][1]["report"]["speed"] is not None
    assert c.post("/api/auto", json={"auto": "auto", "mode": "sim", "sim": "F10"}, headers=H).status_code == 400


def test_school_mode_server_down_with_ai_advice(make, monkeypatch):
    """안양대 모드 S01(학교 서버 장애): 비교 → 학교 쪽 문제 → AI가 할 일을 씀. 설정은 바꾸지 않음"""
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    llm = Scripted(guide={"title": "안양대 서버 응답 없음", "cause": "학교 사이트만 시간 초과",
                          "evidence": ["안양대 사이트 비교: 3곳 모두 응답 없음, 바깥 정상"],
                          "steps": ["휴대폰 데이터로 포털을 열어 보세요", "학교 공지를 확인하세요"]})
    c = make(llm)
    r = c.post("/api/auto", json={"auto": "S", "mode": "sim", "sim": "S01"}, headers=H)
    ev = events(c, r.json()["job_id"])
    types = [t for t, _ in ev]
    assert "school_compare" in types and "auto_guide" in types and "rx" not in types
    s = ev[-1][1]["report"]["school"]
    assert s["after"]["kind"] == "school_down" and s["fix"] is None and len(s["ai_guide"]["steps"]) == 2


def test_school_mode_dns_fixed(make, monkeypatch):
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    c = make()
    r = c.post("/api/auto", json={"auto": "S", "mode": "sim", "sim": "S02", "use_llm": False}, headers=H)
    s = events(c, r.json()["job_id"])[-1][1]["report"]["school"]
    assert s["fix"]["result"] == "kept" and s["after"]["school_ok"] == 2


def test_symptom_about_portal_goes_to_school_mode(make, monkeypatch):
    monkeypatch.setattr("prescriptions.engine.SIM_DELAY", 0)
    c = make()
    r = c.post("/api/auto", json={"auto": "auto", "mode": "sim", "sim": "S03", "symptom": "포털만 안 들어가져요",
                                  "use_llm": False}, headers=H)
    ev = events(c, r.json()["job_id"])
    assert next(d for t, d in ev if t == "auto_symptom")["mode"] == "S"
    assert ev[-1][1]["report"]["school"]["after"]["kind"] == "school_partial"


def test_cancel_before_any_change_stops_right_away(make, monkeypatch):
    """취소 버튼: 검사 중(설정을 바꾸기 전)이면 바로 멈추고 처방은 하지 않음"""
    monkeypatch.setattr("server.orchestrator.SIM_DELAY_SEC", 0.2)
    c = make()
    jid = c.post("/api/auto", json={"mode": "sim", "sim": "F05", "auto": "A", "use_llm": False}, headers=H).json()["job_id"]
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
