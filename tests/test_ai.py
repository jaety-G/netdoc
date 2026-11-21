"""netdoc 출력 검증·재시도·대체, Ollama HTTP 클라이언트."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from ai.netdoc import LLMUnavailable, OllamaClient, diagnose, extract_json, validate
from checks.runner import run_all
from tests.fakes import GOOD_F01, FakeLLM


def f01():
    return run_all(sim="F01", save=False).findings


def test_good_answer():
    r = diagnose(f01(), FakeLLM([GOOD_F01]))
    assert r["ok"] and r["attempts"] == 1 and r["warnings"] == []
    assert r["result"]["prescriptions"] == ["P02", "P01"]
    assert r["stats"]["tokens_per_sec"] == round(110 / 18, 1)


def test_input_is_llm_lines():
    llm = FakeLLM([GOOD_F01])
    diagnose(f01(), llm)
    assert "C06 DNS: 문제, 조회 실패, DNS 서버 1.2.3.4 (수동)" in llm.calls[0]


def test_retry_after_bad_json_then_ok():
    r = diagnose(f01(), FakeLLM(["이건 JSON이 아님", {"status": "문제"}, GOOD_F01]))
    assert r["ok"] and r["attempts"] == 3 and len(r["errors"]) == 2


def test_gives_up_after_three():
    r = diagnose(f01(), FakeLLM(["x", "y", "z"]))
    assert not r["ok"] and r["attempts"] == 3 and "규칙" in r["error"]


def test_unavailable_no_retry():
    llm = FakeLLM([LLMUnavailable("꺼짐")])
    r = diagnose(f01(), llm)
    assert not r["ok"] and len(llm.calls) == 1


def test_unknown_and_wrong_target_prescriptions_removed():
    bad = dict(GOOD_F01, prescriptions=["P99", "P02", "P03", "P02"], evidence=["C06", "C11"])
    res, warns = validate(bad, f01())
    assert res["prescriptions"] == ["P02"]          # P99 카탈로그 밖, P03은 C03이 정상이라 제거, 중복 제거
    assert any("P99" in w for w in warns) and any("P03" in w for w in warns)


def test_root_on_normal_check_warns():
    res, warns = validate(dict(GOOD_F01, root_cause_check="C04 게이트웨이"), f01())
    assert res["root_cause_check"] == "C04" and any("정상인 검사" in w for w in warns)


def test_extract_json_strips_think():
    assert extract_json('<think>음...</think>\n{"a": 1}') == {"a": 1}
    assert extract_json('답: {"a": 2} 끝') == {"a": 2}


# ---------------------------------------------------------- 실제 HTTP 경로 (가짜 Ollama 서버)
class _Handler(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self._send(200, {"models": [{"name": "netdoc:latest"}, {"name": "gemma4:e2b"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _Handler.seen.append(body)
        if "think" in body:
            return self._send(400, {"error": "\"netdoc\" does not support thinking"})
        self._send(200, {"message": {"content": json.dumps(GOOD_F01, ensure_ascii=False)}, "eval_count": 5,
                         "eval_duration": 1e9})


def test_http_client_think_fallback_and_schema():
    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        c = OllamaClient(url=f"http://127.0.0.1:{srv.server_port}")
        assert c.available() == {"running": True, "model": True, "error": ""}
        r = diagnose(f01(), c)
        assert r["ok"]
        assert c.think_supported is False                      # think 거부 → 빼고 다시 보냄
        last = _Handler.seen[-1]
        assert last["format"]["properties"]["prescriptions"]["items"]["enum"][0] == "P01"
        assert last["keep_alive"] == "30m" and last["stream"] is False
    finally:
        srv.shutdown()


def test_http_client_down():
    c = OllamaClient(url="http://127.0.0.1:9")
    assert c.available()["running"] is False
    r = diagnose(f01(), c)
    assert not r["ok"] and "연결할 수 없음" in r["error"]


# ---------------------------------------------------------- 실제 PC 기록으로 (2026-11-05 개발 노트북)
def _replay(name):
    from pathlib import Path
    return run_all(replay=Path(__file__).parent / "fixtures" / name, save=False).findings


def test_real_school_dns_p01_dropped_when_dns_auto():
    # 실제로 AI가 DNS 자동인데 P01(DNS 자동으로)을 골랐던 사례
    ai = {"status": "문제", "title": "DNS 서버 접근 불가", "root_cause_check": "C06", "cause": "x", "evidence": ["C06"],
          "consequences": ["C07"], "fixable": True, "prescriptions": ["P02", "P01"], "explain": "x"}
    res, warns = validate(ai, _replay("real_school_dns"))
    assert res["prescriptions"] == ["P02"] and any("P01" in w and "자동" in w for w in warns)


def test_real_wifi_off_p06_dropped():
    ai = {"status": "문제", "title": "와이파이 연결 실패", "root_cause_check": "C02", "cause": "x", "evidence": ["C02"],
          "consequences": [], "fixable": True, "prescriptions": ["P06"], "explain": "x"}
    res, warns = validate(ai, _replay("real_wifi_off"))
    assert res["prescriptions"] == [] and any("꺼져" in w for w in warns)


def test_missing_netdoc_model_is_created_on_first_run(monkeypatch):
    """팀원 PC 처음 실행: Ollama는 있는데 netdoc 모델이 없으면(/api/show 404) Modelfile로 만든다."""
    import urllib.error
    from ai import netdoc
    c = netdoc.OllamaClient()

    def fake_request(path, body=None, timeout=None):
        raise urllib.error.HTTPError(c.url + path, 404, "model not found", None, None)
    monkeypatch.setattr(c, "_request", fake_request)
    assert c.model_up_to_date() is False
    calls = []
    monkeypatch.setattr(netdoc, "find_ollama", lambda: "ollama")
    monkeypatch.setattr(netdoc.subprocess, "run",
                        lambda *a, **k: calls.append(a[0]) or type("P", (), {"returncode": 0, "stdout": b"", "stderr": b""})())
    assert c.sync_model() == "updated" and calls[0][:2] == ["ollama", "create"]


def test_plan_speed_keeps_only_candidates():
    """B 모드 시도 순서: AI가 후보 밖 ID를 내면 빼고, 실패하면 None (규칙 순서로)"""
    from ai.netdoc import plan_speed

    class C:
        def __init__(self, reply):
            self.reply, self.got = reply, None
        def chat_custom(self, system, content, schema):
            self.got = (system, content, schema)
            if isinstance(self.reply, Exception):
                raise self.reply
            return {"message": {"content": self.reply}}
    c = C('{"order": ["p10", "P99", "P24", "P10"], "reason": "MIMO부터"}')
    assert plan_speed("[측정]", ["P24", "P10"], c) == {"order": ["P10", "P24"], "reason": "MIMO부터"}
    assert c.got[2]["properties"]["order"]["items"]["enum"] == ["P24", "P10"] and "P24 더 좋은 공유기로 옮기기" in c.got[1]
    assert plan_speed("x", ["P24"], C(RuntimeError("timeout"))) is None
    assert plan_speed("x", ["P24"], C('{"order": [], "reason": ""}')) is None


def test_cancel_stops_a_running_ai_answer():
    import pytest
    """규칙 처방이 먼저 고치면 미리 돌던 AI 답을 멈춘다: 스트리밍 중 연결을 끊으면 Ollama도 생성을 멈춤"""
    import http.server
    import threading
    import time as _t
    from ai.netdoc import Cancelled, OllamaClient

    class Slow(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()
            try:
                for _ in range(30):
                    self.wfile.write(b'{"message":{"content":"x"},"done":false}\n')
                    self.wfile.flush()
                    _t.sleep(0.05)
                self.wfile.write(b'{"message":{"content":""},"done":true}\n')
            except OSError:
                pass

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        cli = OllamaClient(url=f"http://127.0.0.1:{srv.server_address[1]}", timeout=10)
        ev = threading.Event()
        threading.Timer(0.2, ev.set).start()
        t0 = _t.monotonic()
        with pytest.raises(Cancelled):
            cli.chat("x", cancel=ev)
        assert _t.monotonic() - t0 < 1.2         # 끝까지(1.5초) 기다리지 않음
        # 취소하지 않으면 스트리밍으로 끝까지 받아 하나로 합침
        r = OllamaClient(url=f"http://127.0.0.1:{srv.server_address[1]}", timeout=10).chat("x", cancel=threading.Event())
        assert r["message"]["content"] == "x" * 30 and r["done"]
    finally:
        srv.shutdown()


def test_guide_and_symptom_helpers():
    import json as _json
    from ai.netdoc import read_symptom, symptom_fallback, write_guide

    class C:
        def __init__(self, ans):
            self.ans = ans

        def chat_custom(self, system, content, schema):
            return {"message": {"content": _json.dumps(self.ans, ensure_ascii=False)}}
    g = write_guide("x", {"title": "t", "cause": "c"},
                    C({"title": "t", "cause": "c", "evidence": ["C08 x"], "steps": ["netsh int ip reset 실행", "규칙 확인"]}))
    assert g["steps"] == ["규칙 확인"] and g["dropped"]
    assert write_guide("x", {}, C({"title": "t", "cause": "c", "evidence": [], "steps": []})) is None
    assert symptom_fallback("인터넷이 너무 느려요")["mode"] == "B"
    assert symptom_fallback("와이파이가 자꾸 끊겨요")["mode"] == "A"
    s = read_symptom("줌만 끊겨요", "sites: x", ["sites"], C({"mode": "A", "probes": ["sites", "nope"], "sites": ["줌"], "why": "w"}))
    assert s["mode"] == "A" and s["probes"] == ["sites"] and s["source"] == "ai"
    assert read_symptom("느려요", "", ["sites"], C({"mode": "Z", "probes": [], "sites": [], "why": ""}))["source"] == "rule"


def test_base_model_change_rebuilds_netdoc(monkeypatch):
    """Modelfile의 기반 모델을 바꾸면(qwen3.5:4b → gemma4:e2b) 지시문이 같아도 netdoc 모델을 다시 만든다"""
    from ai import netdoc
    c = netdoc.OllamaClient()
    system = netdoc.modelfile_system(netdoc.MODELFILE.read_text(encoding="utf-8"))
    info = {"system": system, "details": {"family": "qwen35", "families": ["qwen35"]}}
    monkeypatch.setattr(c, "_request", lambda *a, **k: info)
    assert netdoc.modelfile_base(netdoc.MODELFILE.read_text(encoding="utf-8")) == "gemma4:e2b"
    assert c.model_up_to_date() is False
    info["details"] = {"family": "gemma4", "families": ["gemma4"]}
    assert c.model_up_to_date() is True
    info["details"] = {}
    assert c.model_up_to_date() is True        # 모르면 같다고 봄
