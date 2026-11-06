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
    assert "네트워크 진단" in c.get("/").text
    assert c.get("/static/app.js").status_code == 200
    assert c.get("/api/catalog").json()["P13"]["kind"] == "report"
