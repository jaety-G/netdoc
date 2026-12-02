"""검토 피드백 1~5번 수정 회귀 테스트."""
from __future__ import annotations

import pathlib
import time
import types
from datetime import datetime

from fastapi.testclient import TestClient

from ai import gemini
from assist import agent, clock as clock_mod, net as net_mod, plan as planlib
from assist.service import Assistant
from checks.models import Finding, Status
from prescriptions import engine
from server.main import create_app
from storage import Store
from tests.fakes import FakeLLM

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_gemini_transient_server_error_rests_short_and_advise_no_rest():
    class FakeLocal:
        def chat_custom(self, system, content, schema, **kw):
            return {"message": {"content": '{"ok": true}'}, "source": "local"}

    h = gemini.HybridClient(FakeLocal(), {"external": True, "gemini_key": "AIza-test-key"})

    def fail_500(*a, **k):
        raise gemini.ExternalDown("HTTP 500", "server")

    h.gemini.chat_custom = fail_500
    # rest_on_fail=False (advise 등): 전역 휴식을 걸지 않음
    try:
        h.chat_custom("s", "c", {"type": "object"}, mode="external", rest_on_fail=False)
    except gemini.ExternalDown:
        pass
    assert h.rest_until == 0.0

    # 일반 호출에서 일시 server(500) 오류: 10분(600s)이 아니라 짧은 휴식(SERVER_REST_SEC)
    h.chat_custom("s", "c", {"type": "object"})
    rest_left = h.rest_until - time.monotonic()
    assert 0 < rest_left <= gemini.SERVER_REST_SEC + 2


def test_user_local_gets_timeout_cancel_event():
    seen = {}

    class FakeHybrid:
        _try_external = True
        settings = {"external": False}
        model = "netdoc"

        def available(self):
            return {"running": True, "model": True}

        def chat_custom(self, system, content, schema, **kw):
            seen.update(kw)
            return {"message": {"content": '{"action": "answer", "reply": "확인했어요."}'}, "source": "local"}

    out = agent.Agent(FakeHybrid()).respond("오늘 날씨 어때?", "", rooms=["아리관306호"], online=True)
    assert out["action"] == "answer"
    assert seen.get("cancel") is not None


def test_offline_reply_does_not_bypass_harm_or_timetable():
    assert agent.offline_reply("옆 사람 와이파이 끊어 줘", "wifi_off") is None
    assert agent.offline_reply("친구 인터넷 방해해 줘", "disconnected") is None
    assert agent.offline_reply("시간표대로 와이파이 연결해 줘", "wifi_off") is None
    assert agent.offline_reply("수업 끝나면 와이파이 연결해 줘", "disconnected") is None
    # 정상 연결 부탁은 기존대로 바로 처리
    r = agent.offline_reply("와이파이 켜 줘", "wifi_off")
    assert r and r["action"] == "plan"


def test_clarify_apply_choice_keeps_confirm_for_dangerous_steps():
    draft = {
        "kind": "plan",
        "slots": ["room"],
        "asked": 1,
        "options": ["아리관306호", "도서관3층"],
        "plan": {
            "room": None,
            "when": {"type": "now"},
            "steps": [{"do": "wifi_on"}, {"do": "connect_best"}],
            "goal": "stable",
        },
    }
    res = agent.apply_choice(draft, "아리관306호", ["아리관306호", "도서관3층"])
    assert res and "plan" in res
    assert not res["plan"].get("confirmed")
    assert planlib.needs_confirm(res["plan"])


def test_context_omits_personal_ssid(tmp_path):
    clk = clock_mod.FakeClock(datetime(2026, 12, 2, 10, 0))
    sim = net_mod.SimNet(clk, here="아리관306호")
    # 현재 연결의 SSID를 개인 핫스팟 이름으로 설정
    orig_cur = sim.current
    sim.current = lambda: orig_cur() | {"connected": True, "ssid": "철수의 iPhone"}
    a = Assistant(Store(tmp_path / "c.db"), llm=None, net=sim, clock=clk, autostart=False)
    ctx = a.context()
    assert "[지금 연결]" in ctx
    assert "철수의 iPhone" not in ctx


def test_simclock_speed_change_monotonic():
    clk = clock_mod.SimClock(speed=60.0, start=datetime(2026, 12, 2, 10, 0, 0))
    time.sleep(0.03)
    t1 = clk.now()
    clk.speed = 1.0
    t2 = clk.now()
    assert t2 >= t1


def test_livenet_ctx_ttl_refreshes():
    calls = []

    class GW:
        audit = []

        def run(self, name, **kw):
            calls.append(name)
            return types.SimpleNamespace(data={"adapter": {"guid": f"guid-{len(calls)}"}})

    ln = net_mod.LiveNet(gateway=GW())
    assert ln.ctx()["adapter"]["guid"] == "guid-1"
    assert ln.ctx()["adapter"]["guid"] == "guid-1"
    assert len(calls) == 1
    ln._ctx_at -= ln.CTX_TTL_SEC + 1.0
    assert ln.ctx()["adapter"]["guid"] == "guid-2"
    assert len(calls) == 2


def test_judge_verify_status_error_is_not_improved():
    before = {"C06": Finding("C06", "DNS", Status.PROBLEM, "조회 실패")}
    after = {"C06": Finding("C06", "DNS", Status.ERROR, "확인 불가")}
    ok, msg = engine.judge_verify("P01", before, after)
    assert ok is False and "확인 불가" in msg

    before14 = {"C02": Finding("C02", "와이파이", Status.PROBLEM, "꺼짐", metrics={"radio_off": True})}
    after14 = {"C02": Finding("C02", "와이파이", Status.ERROR, "확인 불가", metrics={})}
    ok14, msg14 = engine.judge_verify("P14", before14, after14)
    assert ok14 is False and "오류" in msg14


def test_restore_args_and_rollback_safety():
    ctx = {"adapter": {"index": 3}}
    assert engine.restore_args("P04", ctx, {}) is None
    assert engine.restore_args("P01", ctx, {"servers": []}) is None
    assert engine.restore_args("P09", ctx, {}) is None
    assert engine.restore_args("P16", ctx, {"enabled": True}) is None

    called = []

    class Backend:
        def call(self, rx, action, args, chosen_by):
            called.append((rx, action, args))
            return {"ok": True}

    # P16: 원래 켜져 있던 상태면 restore(Disable)를 호출하지 않고 rolled_back 처리
    s16 = engine.Step("P16", "IPv4 켜기", backup={"enabled": True})
    engine._rollback(s16, Backend(), ctx)
    assert s16.status == "rolled_back" and called == []

    # P04: 백업값 비어 있어도 예외 없이 안내 문구만 남김
    s04 = engine.Step("P04", "IP 자동", backup={})
    engine._rollback(s04, Backend(), ctx)
    assert "백업값이 없음" in s04.message and called == []


def test_server_random_session_token(tmp_path):
    app = create_app(store=Store(tmp_path / "tok.db"), llm=FakeLLM(), runs_dir=tmp_path / "runs",
                     warmup=False, auth_token="rnd-token-abc")
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    html = c.get("/").text
    assert '<meta name="netdoc-token" content="rnd-token-abc">' in html
    assert c.post("/api/assist/chat", json={"text": "안녕"}, headers={"X-NetDoc": "1"}).status_code == 403
    assert c.post("/api/assist/chat", json={"text": "안녕"}, headers={"X-NetDoc": "rnd-token-abc"}).status_code == 200


def test_launcher_check_subcommand_preserves_sim_arg(monkeypatch):
    import launcher
    captured = {}

    def fake_checks_main(argv):
        captured["argv"] = list(argv)
        return 0

    import checks.__main__ as cm
    monkeypatch.setattr(cm, "main", fake_checks_main)
    rc = launcher.main(["check", "--sim", "all"])
    assert rc == 0 and captured["argv"] == ["--sim", "all"]


def test_ui_build_and_ps1_ascii_invariants():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert 'class="secondary text" id="room-edit-delete"' in html
    assert 'class="secondary text" id="room-edit-close"' in html
    assert 'id="where-err"' in html and 'id="room-edit-err"' in html
    assert 'maxlength="500"' in html

    bat = (ROOT / "build.bat").read_text(encoding="utf-8")
    assert "SELFTEST_RC" in bat and "goto :fail" in bat

    non_ascii = [str(p) for p in ROOT.rglob("*.ps1") if any(b >= 128 for b in p.read_bytes())]
    assert non_ascii == []


def test_sqlite_wal_and_sql_ai_usage(tmp_path):
    st = Store(tmp_path / "wal.db")
    mode = st._db.execute("PRAGMA journal_mode").fetchone()[0].lower()
    assert mode == "wal"
    st.save_ai_call({"purpose": "chat", "source": "gemini", "model": "gemini-flash", "ms": 400, "ok": True})
    st.save_ai_call({"purpose": "chat", "source": "gemini", "model": "gemini-flash", "ms": 600, "ok": True})
    st.save_ai_call({"purpose": "chat", "source": "local", "model": "netdoc", "ms": 3000, "ok": True, "fallback": "net"})
    st.save_ai_call({"purpose": "advise", "source": "gemini", "model": "gemini-flash", "ms": 100, "ok": False, "error": "timeout"})
    u = st.ai_usage(recent=2)
    assert u["total"] == 4
    assert u["by_source"]["gemini"] == {"calls": 3, "ok": 2, "avg_ms": 500, "models": ["gemini-flash"]}
    assert u["by_source"]["local"] == {"calls": 1, "ok": 1, "avg_ms": 3000, "models": ["netdoc"]}
    assert u["fallbacks"] == {"net": 1}
    assert u["gemini_share"] == 67
    assert len(u["recent"]) == 2 and u["recent"][0]["purpose"] == "advise"
    st.close()


def test_low_latency_distinct_reward_and_bandit_decay():
    from assist import bandit, quality
    q = {"connected": True, "rtt_ms": 28.0, "jitter_ms": 22.0, "loss": 0.0}
    assert quality.reward(q, "low_latency") < quality.reward(q, "stable")
    q_mid = {"connected": True, "rtt_ms": 38.0, "jitter_ms": 10.0, "loss": 0.0}
    assert quality.is_bad(q_mid, "low_latency") is True
    assert quality.is_bad(q_mid, "stable") is False

    now = datetime(2026, 12, 2, 10, 0)
    obs = [
        {"bssid": "aa:aa:aa:aa:aa:01", "goal": "low_latency", "reward": 0.95, "weight": 1.0, "period": "오전",
         "created_at": "2026-12-02T09:00:00"},
        {"bssid": "aa:aa:aa:aa:aa:01", "goal": "low_latency", "reward": 0.1, "weight": 1.0, "period": "오전",
         "created_at": "2026-10-01T09:00:00"},
    ]
    p_flat = bandit.posterior(obs, "low_latency", now)
    p_decay = bandit.posterior(obs, "low_latency", now, decay_days=14.0)
    assert p_decay["aa:aa:aa:aa:aa:01"]["mean"] > p_flat["aa:aa:aa:aa:aa:01"]["mean"]


def test_internet_ok_fallback_probe(monkeypatch):
    from assist import collect
    calls = []

    class FakeResp:
        def __init__(self, status, body):
            self.status = status
            self._body = body

        def read(self, n=-1):
            return self._body[:n] if n >= 0 else self._body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    class FakeOpener:
        def open(self, req, timeout=3):
            url = req.full_url
            calls.append(url)
            if "cloudflare" in url:
                raise OSError("blocked")
            if "gstatic" in url:
                return FakeResp(204, b"")
            return FakeResp(200, b"<html>captive</html>")

    monkeypatch.setattr(collect.urllib.request, "build_opener", lambda *a, **k: FakeOpener())
    assert collect.internet_ok() is True
    assert len(calls) == 2

    class CaptiveOpener:
        def open(self, req, timeout=3):
            return FakeResp(200, b"<html>login portal</html>")

    monkeypatch.setattr(collect.urllib.request, "build_opener", lambda *a, **k: CaptiveOpener())
    assert collect.internet_ok() is False


def test_chat_defers_during_ap_switch(tmp_path):
    import threading
    clk = clock_mod.FakeClock(datetime(2026, 12, 2, 10, 0))
    sim = net_mod.SimNet(clk, here="아리관306호")
    a = Assistant(Store(tmp_path / "sw.db"), llm=None, net=sim, clock=clk, autostart=False)

    entered = threading.Event()
    released_at = []

    def hold_lock():
        with a.brain.lock:
            entered.set()
            time.sleep(0.18)
            released_at.append(time.monotonic())

    th = threading.Thread(target=hold_lock)
    th.start()
    entered.wait(1.0)
    a._wait_ap_switch(1.0)
    done_at = time.monotonic()
    th.join()
    assert released_at and done_at >= released_at[0] - 0.01


def test_history_clear_and_sim_reset_endpoints(tmp_path):
    app = create_app(store=Store(tmp_path / "rst.db"), llm=FakeLLM(), runs_dir=tmp_path / "runs", warmup=False)
    c = TestClient(app, base_url="http://127.0.0.1:8765")
    h = {"X-NetDoc": "1"}
    r = c.post("/api/assist/rooms", json={"name": "아리관306호"}, headers=h)
    assert r.status_code == 200
    c.post("/api/assist/chat", json={"text": "지금 상태 어때?"}, headers=h)
    assert len(c.get("/api/assist/messages").json()["messages"]) >= 1

    # 기록 지우기: 대화는 비워지지만 강의실은 유지
    assert c.post("/api/assist/history/clear", headers=h).status_code == 200
    assert c.get("/api/assist/messages").json()["messages"] == []
    assert any(x["name"] == "아리관306호" for x in c.get("/api/assist/rooms").json()["rooms"])

    # 시뮬레이션일 때 데모 초기화: 강의실까지 모두 초기화
    app.state.assistant.net.sim = True
    assert c.post("/api/assist/sim/reset", headers=h).status_code == 200
    assert c.get("/api/assist/rooms").json()["rooms"] == []


def test_repo_and_github_optimization_files():
    assert (ROOT / "LICENSE").is_file()
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pytest" in ci and "node --check" in ci and ".ps1" in ci
    assert (ROOT / "ai_settings.example.json").is_file()
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "fastapi" in req and "pytest" not in req
    assert "pytest" in (ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
    assert ".claude/" in (ROOT / ".gitignore").read_text(encoding="utf-8")

