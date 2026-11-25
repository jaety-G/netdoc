"""외부 AI(Gemini) + 인터넷이 안 될 때만 로컬 AI"""
import io
import json
import urllib.error

import pytest

from ai.gemini import ExternalDown, GeminiClient, HybridClient, to_gemini_schema
from tests.fakes import FakeLLM, GOOD_F01


class FakeOpener:
    """urllib opener 흉내: 경로마다 정해 둔 답 (예외면 던짐). 보낸 요청은 sent에"""
    def __init__(self, routes):
        self.routes, self.sent = routes, []

    def open(self, req, timeout=None):
        self.sent.append((req.get_method(), req.full_url, json.loads(req.data) if req.data else None,
                          req.headers))
        for key, ans in self.routes.items():
            if key in req.full_url:
                ans = ans.pop(0) if isinstance(ans, list) else ans
                if isinstance(ans, Exception):
                    raise ans
                return io.BytesIO(json.dumps(ans).encode())
        raise AssertionError(f"예상 못 한 요청 {req.full_url}")


def http_err(code, body="{}"):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(body.encode()))


def answer(obj):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj, ensure_ascii=False)}]}}],
            "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 120}}


MODELS = {"models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                     {"name": "models/gemini-3.5-flash-lite", "supportedGenerationMethods": ["generateContent"]},
                     {"name": "models/gemini-3.6-flash-preview", "supportedGenerationMethods": ["generateContent"]},
                     {"name": "models/text-embedding-004", "supportedGenerationMethods": ["embedContent"]}]}


def test_schema_conversion_keeps_only_supported_fields():
    s = to_gemini_schema({"type": "object", "additionalProperties": False, "required": ["a"],
                          "properties": {"a": {"type": "array", "items": {"type": "string", "enum": ["P01"]}}}})
    assert s == {"type": "OBJECT", "required": ["a"],
                 "properties": {"a": {"type": "ARRAY", "items": {"type": "STRING", "enum": ["P01"]}}}}


def test_gemini_picks_light_model_and_returns_ollama_shape():
    op = FakeOpener({"models?": MODELS, ":generateContent": answer(GOOD_F01)})
    g = GeminiClient("KEY-123", opener=op)
    r = g.generate("지시문", "C06 DNS: 문제", {"type": "object"})
    assert json.loads(r["message"]["content"])["title"] == "DNS 설정 오류"
    assert r["model"] == "gemini-3.5-flash-lite" and g.model == "gemini-3.5-flash-lite"   # preview는 빼고 flash-lite 먼저
    method, url, body, headers = op.sent[-1]
    assert "gemini-3.5-flash-lite:generateContent" in url and "KEY-123" not in url        # 키는 주소가 아니라 헤더로
    assert headers.get("X-goog-api-key") == "KEY-123"
    assert body["systemInstruction"]["parts"][0]["text"] == "지시문"
    assert body["generationConfig"]["responseMimeType"] == "application/json"


def test_gemini_tries_next_model_when_one_is_over_quota():
    op = FakeOpener({"models?": MODELS, "flash-lite:generateContent": http_err(429, '{"error":"quota"}'),
                     "2.5-flash:generateContent": answer(GOOD_F01)})
    r = GeminiClient("K", opener=op).generate("s", "c", None)
    assert r["model"] == "gemini-2.5-flash"


def test_gemini_retries_without_schema_when_model_rejects_it():
    op = FakeOpener({":generateContent": [http_err(400, "bad schema"), answer(GOOD_F01)]})
    r = GeminiClient("K", model="gemini-x", opener=op).generate("s", "c", {"type": "object"})
    assert r["model"] == "gemini-x" and "responseSchema" not in op.sent[-1][2]["generationConfig"]


class FakeGemini:
    def __init__(self, key, model=""):
        self.key, self.want, self.model, self.calls, self.fail = key, model, "gemini-test", [], None

    def generate(self, system, content, schema, cancel=None, timeout=None):
        self.calls.append((system[:20], content))
        self.timeout = timeout
        if self.fail:
            raise self.fail
        return {"message": {"content": json.dumps(GOOD_F01, ensure_ascii=False)}, "model": "gemini-test",
                "source": "gemini"}


def hybrid(key="K", external=True):
    return HybridClient(FakeLLM(), {"gemini_key": key, "gemini_model": "", "external": external}, gemini_factory=FakeGemini)


def test_hybrid_uses_gemini_when_online_and_local_when_offline():
    """인터넷이 되면 Gemini (넷닥 지시문을 system으로), 연결이 안 되면 바로 로컬 AI. 1분 동안은 Gemini를 다시 기다리지 않음"""
    from ai.netdoc import diagnose
    from checks.runner import run_all
    h = hybrid()
    r = diagnose(run_all(sim="F01", save=False).findings, h)
    assert r["ok"] and r["model"] == "gemini-test" and h.last_source == "gemini" and not h.local.calls
    assert "넷닥" in h.gemini.calls[0][0] or h.gemini.calls[0][0]           # Modelfile 지시문
    h.gemini.fail = ExternalDown("연결 안 됨", "net")
    r = diagnose(run_all(sim="F01", save=False).findings, h)
    assert r["ok"] and r["model"] == "netdoc" and h.last_source == "local" and len(h.local.calls) == 1
    n = len(h.gemini.calls)
    diagnose(run_all(sim="F01", save=False).findings, h)
    assert len(h.gemini.calls) == n                                       # 쉬는 동안은 바로 로컬


def test_hybrid_stops_using_wrong_key_and_respects_off_switch():
    h = hybrid()
    h.gemini.fail = ExternalDown("HTTP 403", "auth")
    h.chat("x")
    assert h.disabled_reason and not h.external_on and h.status()["disabled_reason"]
    off = hybrid(external=False)
    off.chat("x")
    assert off.gemini.calls == [] and off.last_source == "local"
    nokey = hybrid(key="")
    assert nokey.gemini is None and nokey.chat("x")["source"] == "local"
    assert hybrid().chat("x", num_predict=1)["source"] == "local"            # 예열은 로컬만


def test_hybrid_reports_ready_even_without_local_ai():
    h = HybridClient(FakeLLM(running=False), {"gemini_key": "K", "external": True}, gemini_factory=FakeGemini)
    a = h.available()
    assert a["running"] and a["model"] and a["external"] and a["local"]["running"] is False
    assert h.warmup() == 0.0 and h.sync_model() == "same"


def test_settings_api_saves_key_masked(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import netdoc_paths
    from server.main import create_app
    from storage import Store
    monkeypatch.setattr(netdoc_paths, "DATA", tmp_path)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("ai.gemini.GeminiClient.models", lambda self: ["gemini-3.5-flash-lite"])
    h = HybridClient(FakeLLM(), {"gemini_key": "", "external": True}, gemini_factory=FakeGemini)
    c = TestClient(create_app(store=Store(tmp_path / "t.db"), llm=h, runs_dir=tmp_path / "runs", warmup=False))
    H = {"X-NetDoc": "1", "host": "127.0.0.1:8765"}
    assert c.get("/api/ai/settings", headers=H).json()["has_key"] is False
    r = c.post("/api/ai/settings", json={"gemini_key": "AIzaSyABCDEFGHIJKLMNOP"}, headers=H).json()
    assert r["has_key"] and r["key"] == "AIza…MNOP" and r["test"]["ok"] and "AIzaSyABCDEFGHIJKLMNOP" not in json.dumps(r)
    assert json.loads((tmp_path / "ai_settings.json").read_text(encoding="utf-8"))["gemini_key"] == "AIzaSyABCDEFGHIJKLMNOP"
    st = c.get("/api/status", headers=H).json()["ai"]
    assert st["state"] == "ready" and st["source"] == "gemini"
    r = c.post("/api/ai/settings", json={"external": False}, headers=H).json()
    assert r["external"] is False and r["external_on"] is False


def test_hybrid_records_every_call_with_model_time_result_and_fallback():
    """모든 AI 호출 기록: Gemini 성공, Gemini 실패 → 로컬(넘긴 이유), 예상 못 한 오류도 로컬로"""
    from ai import usage
    calls = []
    h = hybrid()
    h.on_call = calls.append
    with usage.purpose("guide"):
        h.chat_custom("s", "x", {"type": "object"})
    assert calls[-1]["source"] == "gemini" and calls[-1]["ok"] and calls[-1]["purpose"] == "guide"
    assert calls[-1]["model"] == "gemini-test" and calls[-1]["ms"] >= 0
    h.gemini.fail = ExternalDown("HTTP 429", "quota")
    h.chat("x")
    assert [(c["source"], c["ok"], c["fallback"]) for c in calls[-2:]] == [("gemini", False, ""),
                                                                         ("local", True, "무료 사용량 초과")]
    h.chat("x")                                                      # 쉬는 동안: Gemini는 부르지 않고 이유만
    assert calls[-1]["source"] == "local" and calls[-1]["fallback"].startswith("잠시 쉬는 중")
    h2 = hybrid()
    h2.on_call = calls.append
    h2.gemini.fail = ValueError("뜻밖의 오류")
    assert h2.chat("x")["source"] == "local" and calls[-1]["fallback"] == "Gemini 처리 오류"
    assert h2.rest_until == 0.0                                      # 예상 못 한 오류는 쉬지 않음
    nokey = hybrid(key="")
    nokey.on_call = calls.append
    nokey.chat("x")
    assert calls[-1]["fallback"] == "키 없음"


def test_usage_api_counts_gemini_and_local(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import netdoc_paths
    from server.main import create_app
    from storage import Store
    monkeypatch.setattr(netdoc_paths, "DATA", tmp_path)
    st = Store(tmp_path / "t.db")
    for c in [{"purpose": "guide", "source": "gemini", "model": "gemini-3.5-flash-lite", "ms": 2000, "ok": True},
              {"purpose": "diagnose", "source": "gemini", "model": "gemini-3.5-flash-lite", "ms": 900, "ok": False,
               "error": "HTTP 429"},
              {"purpose": "diagnose", "source": "local", "model": "netdoc", "ms": 40000, "ok": True,
               "fallback": "무료 사용량 초과"}]:
        st.save_ai_call(c)
    h = hybrid()
    c = TestClient(create_app(store=st, llm=h, runs_dir=tmp_path / "runs", warmup=False))
    assert h.on_call is not None
    u = c.get("/api/ai/usage", headers={"host": "127.0.0.1:8765"}).json()
    assert u["by_source"]["gemini"] == {"calls": 2, "ok": 1, "avg_ms": 2000, "models": ["gemini-3.5-flash-lite"]}
    assert u["by_source"]["local"]["avg_ms"] == 40000 and u["gemini_share"] == 50
    assert u["fallbacks"] == {"무료 사용량 초과": 1} and u["recent"][0]["source"] == "local"
    assert u["purpose_ko"]["guide"] == "직접 고치는 방법"


def test_busy_model_moves_to_next_model():
    """11/25 채팅 40개 점검: flash-lite가 503(수요 많음)으로 자주 실패 → 다음 모델로, 그 모델은 1분만 피함"""
    import time as _t
    from ai import gemini
    op = FakeOpener({":generateContent": [http_err(503, "high demand"), answer(GOOD_F01)]})
    c = GeminiClient("K", opener=op)
    c._listed = ["gemini-lite", "gemini-flash"]
    r = c.generate("s", "c", {"type": "object"})
    assert r["model"] == "gemini-flash"
    left = c._bad_models["gemini-lite"] - _t.monotonic()
    assert 0 < left <= gemini.BUSY_REST_SEC
