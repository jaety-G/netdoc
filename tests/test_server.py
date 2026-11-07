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
    assert "무엇이 불편하세요" in c.get("/").text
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
    assert "auto_round" not in types and "speed_plan" in types and types.count("speed_try") == 2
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
    """새 화면: 처음 화면 버튼 A·B, 숫자 글꼴은 web/fonts에 포함 (오프라인)"""
    c = make()
    html = c.get("/").text
    assert 'data-auto="A"' in html and 'data-auto="B"' in html and 'id="monitor"' in html
    r = c.get("/static/fonts/barlow-semi-condensed-latin-600-normal.woff2")
    assert r.status_code == 200 and len(r.content) > 10000
    assert "speed.cloudflare.com" in html          # 밖으로 나가는 통신은 속도 측정뿐이라고 화면에 밝힘
