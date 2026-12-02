"""비서 (assist/): 품질, 밴딧, 계획 틀, 규칙 읽기, 실행기, 에이전트, 서비스."""
import json
import random
from datetime import datetime, timedelta

import pytest

from assist import bandit, plan as P, quality
from assist.agent import invented_numbers, quick_parse
from assist.brain import Brain
from assist.clock import FakeClock
from assist.db import AssistStore
from assist.net import SimNet, normalize
from assist.runner import Runner
from assist.service import Assistant
from storage import Store

ROOMS = ["아리관306호", "아리관305호", "도서관3층"]
A1, A2, B1 = "70:5d:cc:30:06:01", "70:5d:cc:30:06:02", "70:5d:cc:30:05:01"


@pytest.fixture
def env():
    c = FakeClock(datetime(2026, 11, 17, 9, 0))         # 화요일 오전 (A1이 붐비는 10~13시 전)
    db = AssistStore(Store(":memory:"))
    net = SimNet(c, here="아리관306호", seed=1)
    brain = Brain(net, db, c, random.Random(2))
    notes = []
    run = Runner(brain, db, c, notify=lambda t, x, k: notes.append((k, x)))
    return {"c": c, "db": db, "net": net, "brain": brain, "run": run, "notes": notes}


def run_plan(env, p, rooms=ROOMS):
    p = P.resolve(P.validate(p, rooms), env["c"].now())
    t = env["run"].submit(p, start=False)
    env["run"]._run(t)
    return t


# ---------------------------------------------------------------- 품질
def test_quality_summary_and_states():
    q = quality.summarize_ping({"target": "10.0.0.1", "sent": 10, "rtts": [4, 5, 4, 6, 5, 4, 5, 5, 4, 5]})
    assert q["loss"] == 0 and q["rtt_ms"] == 5 and quality.state(q) == "좋음" and quality.reward(q) == 1.0
    bad = quality.summarize_ping({"target": "10.0.0.1", "sent": 10, "rtts": [80, 200, 90, 150, 300, 120]})
    assert bad["loss"] == 0.4 and quality.state(bad) == "나쁨" and quality.reward(bad) < 0.1
    gone = quality.summarize_ping({"target": "", "sent": 0})
    assert quality.state(gone) == "끊김" and quality.reward(gone) == 0
    # '절대'면 손실이 조금만 있어도 나쁨으로 봄
    some = quality.summarize_ping({"target": "x", "sent": 10, "rtts": [5] * 9})
    assert not quality.is_bad(some) and quality.is_bad(some, strict=True)
    assert quality.reward(q, "fast", 40) == pytest.approx(0.632, abs=0.01)


# ---------------------------------------------------------------- 밴딧
def _obs(b, r, t, n=1, goal="stable"):
    return [{"bssid": b, "goal": goal, "reward": r, "weight": 1.0, "period": bandit.period_of(t),
             "created_at": t.isoformat()} for _ in range(n)]


def test_bandit_prefers_learned_ap_over_strong_signal():
    """신호가 센 A1보다 기록이 좋은 A2를 고른다 (신호로 품질을 못 맞힘, 11/12 실측)"""
    now = datetime(2026, 11, 17, 11, 0)
    vis = [{"bssid": A1, "quality": 92, "connectable": True}, {"bssid": A2, "quality": 74, "connectable": True}]
    obs = _obs(A1, 0.2, now - timedelta(days=1), 6) + _obs(A2, 0.95, now - timedelta(days=1), 6)
    safe = bandit.rank(obs, vis, "stable", now, explore=False)
    assert safe[0]["bssid"] == A2 and safe[0]["raw"] == 6
    picks = [bandit.rank(obs, vis, "stable", now, random.Random(i))[0]["bssid"] for i in range(200)]
    assert picks.count(A2) > 180          # 거의 항상 A2, 아주 가끔만 A1 시험


def test_bandit_explores_unknown_ap_and_keeps_old_records():
    now = datetime(2026, 11, 17, 11, 0)
    vis = [{"bssid": A1, "quality": 80, "connectable": True}, {"bssid": A2, "quality": 80, "connectable": True}]
    obs = _obs(A1, 0.6, now - timedelta(days=1), 3)
    picks = [bandit.rank(obs, vis, "stable", now, random.Random(i))[0]["bssid"] for i in range(300)]
    assert 40 < picks.count(A2) < 260     # 모르는 공유기도 꽤 시험해 봄
    old = _obs(A2, 1.0, now - timedelta(days=60), 5)
    post = bandit.posterior(old, "stable", now)
    assert post[A2]["n"] == 5.0           # 반감기 없음 (11/25): 날짜와 관계없이 같은 무게 (시간대만 가림, _obs는 같은 시간대)
    # 약한 공유기·저장 안 된 공유기는 후보가 아님
    vis2 = vis + [{"bssid": "aa:aa:aa:aa:aa:aa", "quality": 10, "connectable": True},
                  {"bssid": "bb:bb:bb:bb:bb:bb", "quality": 90, "connectable": False}]
    assert {a["bssid"] for a in bandit.rank([], vis2, "stable", now)} == {A1, A2}


def test_normalize_hides_hotspots_and_unsaved_wifi():
    raw = SimNet(FakeClock(), here="아리관306호").raw()
    n = normalize(raw)
    assert {a["ssid"] for a in n["aps"]} == {"ANYANG_UNIV"} and n["hidden"] == 1      # '민수의 iPhone' 빠짐
    assert n["current"]["connected"] and n["current"]["bssid"] == A1


# ---------------------------------------------------------------- 계획 틀
def test_plan_validate_and_describe():
    p = P.validate({"room": "아리관306호", "strict": True, "when": {"type": "now"},
                    "steps": [{"do": "connect_best"}, {"do": "guard"}], "until": {"type": "minutes", "minutes": 60}},
                   ROOMS)
    assert P.describe(p) == "지금 아리관306호에서 가장 안정적인 공유기에 연결, 1시간 동안 절대 안 끊기게 유지"
    assert P.needs_confirm(p)
    q = P.validate({"when": {"type": "after", "minutes": 5}, "steps": [{"do": "connect_best"}]}, ROOMS)
    assert not P.needs_confirm(q) and P.describe(q).startswith("5분 뒤")
    z = P.validate({"when": {"type": "app_start", "app": "zoom", "repeat": True},
                    "steps": [{"do": "connect_best"}, {"do": "guard"}], "until": {"type": "app_exit"}}, ROOMS)
    assert z["until"] == {"type": "app_exit", "app": "zoom"} and P.describe(z).startswith("줌이 켜지면 (그때마다)")
    assert P.validate({"room": "공학관101호", "when": {"type": "now"}, "steps": [{"do": "measure"}]}, ROOMS)["new_room"]


@pytest.mark.parametrize("bad, msg", [
    ({"when": {"type": "now"}, "steps": [{"do": "format_disk"}]}, "모르는 행동"),
    ({"when": {"type": "tomorrow"}, "steps": [{"do": "measure"}]}, "모르는 시작 조건"),
    ({"when": {"type": "after", "minutes": 99999}, "steps": [{"do": "measure"}]}, "범위 밖"),
    ({"when": {"type": "at", "time": "25:00"}, "steps": [{"do": "measure"}]}, "시:분"),
    ({"when": {"type": "now"}, "steps": [{"do": "connect", "bssid": "x; rm -rf"}]}, "공유기 주소"),
    ({"when": {"type": "room_visible"}, "steps": [{"do": "measure"}]}, "강의실"),
    ({"when": {"type": "now"}, "steps": [{"do": "guard"}], "until": {"type": "minutes", "minutes": 5000}}, "범위 밖"),
    ({"when": {"type": "now"}, "steps": [{"do": "measure"}] * 7}, "1~6개"),
    ({"when": {"type": "app_start", "app": "notepad"}, "steps": [{"do": "measure"}]}, "프로그램"),
])
def test_plan_rejects_parts_outside_the_frame(bad, msg):
    with pytest.raises(P.PlanError, match=msg):
        P.validate(bad, ROOMS)


# ---------------------------------------------------------------- 규칙 읽기 (AI 없을 때)
@pytest.mark.parametrize("text, expect", [
    ("5분 뒤 강의실 도착하니까 그때 세팅해 줘", "5분 뒤 가장 안정적인 공유기에 연결"),
    ("오늘 회의 있으니까 1시간 동안 절대 안 끊기게 해 줘", "지금 가장 안정적인 공유기에 연결, 1시간 동안 절대 안 끊기게 유지"),
    ("306호 연결해줘", "지금 아리관306호에서 가장 안정적인 공유기에 연결"),
    ("줌 켜지면 알아서 안정적으로 해줘", "줌이 켜지면 (그때마다) 가장 안정적인 공유기에 연결, 줌 끝날 때까지 유지"),
    ("이 다운로드 끝날 때까지 제일 빠른 걸로", "지금 가장 빠른 공유기에 연결, 다운로드가 끝날 때까지 유지"),
    ("오후 3시에 도서관3층 와이파이 맞춰줘", "15:00에 도서관3층에서 가장 안정적인 공유기에 연결"),
    ("30분 동안 게임할 건데 핑 안 튀게", "지금 가장 지연이 적은 공유기에 연결, 30분 동안 유지"),
    ("고정 풀어줘", "지금 고정 풀기"),
])
def test_quick_parse_common_requests(text, expect):
    r = quick_parse(text, ROOMS)
    assert r["action"] == "plan"
    assert P.describe(P.validate(r["plan"], ROOMS)) == expect


def test_quick_parse_question_and_no_timetable():
    assert quick_parse("아까 왜 끊겼어?", ROOMS)["rule_answer"]   # 질문은 기록으로 답 (11/27: 연결 부탁으로 읽지 않게, Gemini가 되면 Gemini 먼저)


def test_invented_numbers():
    ctx = "[최근 측정] 지연 중앙값 6ms, 끊김 2번"
    assert invented_numbers("지연은 6ms였고 끊김 2번이에요", ctx) == []
    assert invented_numbers("속도가 180Mbps라서 빨라요", ctx) == ["180Mbps"]


# ---------------------------------------------------------------- 실행기
def test_after_plan_waits_then_connects_and_learns(env):
    env["net"].move("복도")
    t = run_plan(env, {"room": "아리관306호", "when": {"type": "after", "minutes": 5}, "steps": [{"do": "connect_best"}]})
    assert t.status == "done" and env["c"].now() >= datetime(2026, 11, 17, 9, 5)
    room = env["db"].room_by_name("아리관306호")
    assert room and env["db"].obs(room["id"])                     # 처음 듣는 강의실은 목록에 추가하고 기록
    assert env["brain"].here() == room["id"]


def test_guard_moves_when_current_ap_goes_bad(env):
    """지키는 중 지금 공유기가 나빠지면 (두 번 연속) 기록이 나은 공유기로 옮기고, 옮긴 횟수를 보고"""
    rid = env["db"].add_room("아리관306호", env["c"].now())["id"]
    for _ in range(4):
        env["db"].add_obs(rid, A2, "ANYANG_UNIV", "stable", 0.9, "오전", env["c"].now())
    env["net"].connect(A1, "ANYANG_UNIV")
    env["net"].degrade(A1, 0.6)
    t = run_plan(env, {"room": "아리관306호", "when": {"type": "now"}, "steps": [{"do": "guard"}],
                       "until": {"type": "minutes", "minutes": 10}})
    g = t.stats["guard"]
    assert g["moves"] == 1 and env["net"].cur == A2
    assert any("옮겼어요" in x for _, x in env["notes"]) and "옮김 1번" in t.summary
    assert not env["net"].pinned           # 끝나면 고정 풀기


def test_guard_stops_moving_when_everything_is_bad(env):
    """옮겨도 나쁘면 학교 회선 문제로 보고 더 옮기지 않는다"""
    env["db"].add_room("아리관306호", env["c"].now())
    for b in (A1, A2, B1, "70:5d:cc:30:05:02"):
        env["net"].degrade(b, 0.7)
    t = run_plan(env, {"room": "아리관306호", "when": {"type": "now"}, "steps": [{"do": "guard"}],
                       "until": {"type": "minutes", "minutes": 20}, "max_moves": 5})
    assert t.stats["guard"]["moves"] == 1
    assert any("학교 회선" in x for _, x in env["notes"])


def test_strict_guard_pins_and_releases(env):
    t = run_plan(env, {"room": "아리관306호", "strict": True, "when": {"type": "now"},
                       "steps": [{"do": "connect_best"}, {"do": "guard"}], "until": {"type": "minutes", "minutes": 30}})
    assert t.status == "done" and ("connect", A1) in env["net"].calls or ("connect", A2) in env["net"].calls
    assert not env["net"].pinned and env["brain"].pinned_by is None and env["brain"].guard_owner is None


def test_app_start_trigger_and_app_exit(env):
    """줌이 켜지면 시작, 줌이 꺼지면 지키기 끝"""
    net, c = env["net"], env["c"]
    p = P.resolve(P.validate({"when": {"type": "app_start", "app": "zoom"}, "steps": [{"do": "guard"}],
                              "until": {"type": "app_exit"}}, ROOMS), c.now())
    t = env["run"].submit(p, start=False)
    calls = {"n": 0}
    orig = net.activity

    def activity(names):
        calls["n"] += 1
        if calls["n"] == 3:
            net.set_app("Zoom", True)
        if calls["n"] == 12:
            net.set_app("Zoom", False)
        return orig(names)
    net.activity = activity
    env["run"]._run(t)
    assert t.status == "done" and "연결을 유지했어요" in t.summary
    assert any("줌이 켜졌어요" in x["text"] for x in t.log) and any("꺼져서" in x["text"] for x in t.log)


def test_download_done_until(env):
    net = env["net"]
    net.set_download(30)
    seen = {"n": 0}
    orig = net.activity

    def activity(names):
        seen["n"] += 1
        if seen["n"] == 6:
            net.set_download(0)
        return orig(names)
    net.activity = activity
    t = run_plan(env, {"goal": "fast", "when": {"type": "now"}, "steps": [{"do": "guard"}],
                       "until": {"type": "download_done"}})
    assert any("다운로드가 끝나" in x["text"] for x in t.log)


def test_cancel_releases_pin(env):
    p = P.resolve(P.validate({"room": "아리관306호", "strict": True, "when": {"type": "now"},
                              "steps": [{"do": "connect_best"}, {"do": "guard"}], "until": {"type": "manual"}}, ROOMS),
                  env["c"].now())
    t = env["run"].submit(p, start=False)
    orig = env["brain"].measure
    n = {"k": 0}

    def measure(*a, **kw):
        n["k"] += 1
        if n["k"] == 5:
            env["run"].cancel(t.id)
        return orig(*a, **kw)
    env["brain"].measure = measure
    env["run"]._run(t)
    assert t.status == "cancelled" and not env["net"].pinned and env["brain"].guard_owner is None


def test_missed_time_is_reported_not_run(env):
    p = P.resolve(P.validate({"when": {"type": "after", "minutes": 5}, "steps": [{"do": "connect_best"}]}, ROOMS),
                  env["c"].now() - timedelta(hours=2))
    t = env["run"].submit(p, start=False)
    env["run"]._run(t)
    assert t.status == "expired" and "놓쳤어요" in t.summary and ("connect", A2) not in env["net"].calls


def test_room_visible_needs_records(env):
    t = run_plan(env, {"room": "도서관3층", "when": {"type": "room_visible"}, "steps": [{"do": "notify", "text": "도착"}]})
    assert t.status == "expired" and "기록이 아직 없어" in t.summary


# ---------------------------------------------------------------- 에이전트 + 서비스
class AgentLLM:
    """chat_custom 지시문마다 정해 둔 답을 차례로"""
    model = "gemini-3.5-flash-lite"

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def chat_custom(self, system, content, schema):
        self.calls.append((system[:20], content))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return {"message": {"content": json.dumps(a, ensure_ascii=False)}, "source": "gemini", "model": self.model}


def make_asst(llm=None, here="복도", start=datetime(2026, 11, 17, 10, 48)):
    c = FakeClock(start)
    net = SimNet(c, here=here, seed=3)
    a = Assistant(Store(":memory:"), llm, net=net, clock=c, autostart=False, rng=random.Random(4))
    return a, net, c


def test_ai_builds_new_kind_of_plan_and_it_runs():
    """처음 보는 부탁 → AI가 부품을 조립한 계획 → 검사 → 실행"""
    llm = AgentLLM({"action": "plan", "reply": "도서관에 도착하면 빠른 공유기로 맞추고 속도를 재 둘게요.",
                    "plan": {"room": "도서관3층", "goal": "fast", "when": {"type": "after", "minutes": 3},
                             "steps": [{"do": "connect_best"}, {"do": "measure", "speed": True}, {"do": "report"}]}})
    a, net, c = make_asst(llm, here="도서관3층")
    q = a.chat("3분 뒤에 도서관 가서 과제 영상 올릴 건데 미리 빠른 걸로 해놔")[-1]
    assert q["data"].get("confirm") and "처음 듣는 강의실" in q["text"]     # 처음 듣는 강의실은 묻고 (11/27)
    a.chat("네")
    a.runner.join(5)
    texts = [m["text"] for m in a.messages()]
    assert "도서관에 도착하면" in texts[1] and any("속도" in x and "Mbps" in x for x in texts[2:])
    assert "[강의실]" in llm.calls[0][1] and "[학생]" in llm.calls[0][1]
    assert a.db.room_by_name("도서관3층")


def test_ai_plan_outside_frame_is_retried_then_rule():
    llm = AgentLLM({"action": "plan", "reply": "x", "plan": {"when": {"type": "now"}, "steps": [{"do": "hack"}]}},
                   {"action": "plan", "reply": "지금 연결할게요.", "plan": {"when": {"type": "now"},
                                                                           "steps": [{"do": "connect_best"}]}})
    a, net, c = make_asst(llm, here="아리관306호")
    a.chat("와이파이 좋은 걸로")
    assert "틀에 맞지 않아요" in llm.calls[1][1]
    a.runner.join(5)
    assert any("연결했어요" in m["text"] or "그대로 둬요" in m["text"] for m in a.messages())


def test_long_guard_asks_once_then_runs():
    llm = AgentLLM({"action": "plan", "reply": "회의 동안 지킬게요.",
                    "plan": {"strict": True, "when": {"type": "now"}, "steps": [{"do": "connect_best"}, {"do": "guard"}],
                             "until": {"type": "minutes", "minutes": 60}}})
    a, net, c = make_asst(llm, here="아리관306호")
    out = a.chat("오늘 회의 있으니까 1시간 동안 절대 안 끊기게 해 줘")
    q = out[-1]
    assert q["data"]["confirm"] and "이렇게 할까요?" in q["text"] and "회선" in q["text"]
    assert not a.runner.tasks
    a.chat("네")
    a.runner.join(5)
    t = next(iter(a.runner.tasks.values()))
    assert t.status == "done" and "60분 동안 연결을 유지했어요" in t.summary


def test_rule_answer_when_ai_is_off():
    a, net, c = make_asst(None, here="아리관306호")
    a.db.add_event(c.now(), "drop", None, A1, {})
    out = a.chat("아까 왜 끊겼어?")
    assert "끊김" in out[-1]["text"] and "1번 공유기" in out[-1]["text"] and ":" not in out[-1]["text"].split("끊김")[1][:12]


def test_question_kinds_rule_only_what_records_answer():
    """12/1 실사용: 와이파이가 끊겼을 때 모든 질문이 같은 기록 틀로 답함. 규칙은 세 가지만, 나머지는 AI에게"""
    from assist.agent import question_kind
    rooms = ["비전관705호", "아리관306호"]
    here = "비전관705호"
    assert question_kind("지금 와이파이 상태 어때?", rooms, here) == "now"
    assert question_kind("아까 왜 끊겼어?", rooms, here) == "why"
    assert question_kind("어제 왜 인터넷 안 됐어요?", rooms, here) == "why"     # 채팅 40개 32번
    assert question_kind("오늘 와이파이 어땠어?", rooms, here) == "summary"
    for t in ("비전관 705호의 데이터 맞아?", "아리관306호는 어땠어?", "제일 빠른 공유기가 뭐야?", "어떻게 하면 빨라져?"):
        assert question_kind(t, rooms, here) == "ai", t
    for t in ("지금 연결해 줘", "1시간 동안 안 끊기게 해줘"):
        assert question_kind(t, rooms, here) is None, t
    assert quick_parse("비전관 705호의 데이터 맞아?", rooms, here) is None
    from assist.agent import offline_reply
    assert offline_reply("지금 와이파이 상태 어때?", "disconnected") is None


def test_rule_answer_per_room_now_and_fallback():
    """기록 답은 지금 강의실 기록만, '지금 어때'는 실시간 값, AI가 없으면 다른 질문도 기록으로 + 알림 (12/1)"""
    a, net, c = make_asst(None, here="아리관306호")
    rid = a.add_room("아리관306호")["id"]
    a.set_here(rid)
    other = a.add_room("비전관705호")["id"]
    for i in range(3):
        a.db.add_sample(c.now(), other, {"bssid": A1}, {"connected": True, "rtt_ms": 200, "jitter_ms": 5, "loss": 0})
    a.db.add_sample(c.now(), rid, {"bssid": A1}, {"connected": True, "rtt_ms": 4, "jitter_ms": 1, "loss": 0})
    t = a.rule_answer("summary")
    assert "아리관306호" in t and "측정 1번" in t and "latency" in t and "지연" not in t
    a.live_sample()
    t = a.rule_answer("now")
    assert "지금" in t and "연결 상태는" in t and "latency" in t
    out = a.chat("비전관 705호의 데이터 맞아?")
    assert "정확히 답하기 어려워서" in out[-1]["text"]


def test_set_here_only_sets_place():
    """시작할 때 고른 장소 (11/30): 장소만 바꾸고 연결은 안 함, 없는 강의실은 거절, None은 모름"""
    a, net, c = make_asst(None, here="아리관306호", start=datetime(2026, 11, 30, 9, 0))
    rid = a.add_room("수봉관7층")["id"]
    cur = net.cur
    assert a.set_here(rid)["here"] == "수봉관7층" and net.cur == cur and not a.runner.views()
    assert a.set_here(None)["here"] is None
    with pytest.raises(KeyError):
        a.set_here(9999)


def test_press_room_connects_and_watch_releases_pin():
    a, net, c = make_asst(None, here="아리관306호", start=datetime(2026, 11, 17, 9, 0))
    rid = a.add_room("아리관306호")["id"]
    net.degrade(A1, 0.8)        # 지금 공유기가 나빠서 다른 공유기로 옮겨 고정
    a.press_room(rid)
    a.runner.join(5)
    assert net.pinned and a.brain.pinned_by and net.cur != A1
    net.move(None)              # 강의실을 떠남 → 고정한 공유기가 안 보임
    a.tick()
    assert not net.pinned and "고정을 풀었어요" in a.messages()[-1]["text"]


def test_advisor_decides_during_guard():
    """지키는 중 옮길지 애매할 때 AI에게 물음 (AI가 '기다리자'면 안 옮김)"""
    llm = AgentLLM(*[{"move": False, "why": "잠깐 나쁜 것일 수 있어 조금 더 지켜볼게요"}] * 5)
    a, net, c = make_asst(llm, here="아리관306호", start=datetime(2026, 11, 17, 9, 0))
    a.add_room("아리관306호")
    net.connect(A1, "ANYANG_UNIV")
    net.degrade(A1, 0.6)
    p = P.resolve(P.validate({"room": "아리관306호", "when": {"type": "now"}, "steps": [{"do": "guard"}],
                              "until": {"type": "minutes", "minutes": 3}}, ROOMS), c.now())
    t = a.runner.submit(p, start=False)
    a.runner._run(t)
    assert any("조금 더 지켜볼게요" in x["text"] for x in t.log)
    assert len(llm.calls) == 2 and llm.calls[0][0].startswith("너는 넷닥(네트워크 닥터)이다")    # 1분에 한 번, 두 번까지만
    assert t.stats["guard"]["moves"] == 1        # '기다리자' 두 번 뒤에도 계속 나쁘면 규칙이 옮김 (12/1)
    assert "공유기" in llm.calls[0][1] and A1 not in llm.calls[0][1]          # AI에게는 공유기 주소 대신 이름만


def test_advisor_skipped_when_dropped_and_gemini_only():
    """연결 유지 중 끊김이면 AI에게 묻지 않고 규칙대로 옮김. 물을 때는 Gemini만 5초 안에, 안 되면 규칙 (12/1)"""
    from assist import agent as agent_mod
    llm = AgentLLM(*[{"move": False, "why": "기다려 볼게요"}] * 5)
    a, net, c = make_asst(llm, here="아리관306호", start=datetime(2026, 11, 17, 9, 0))
    a.add_room("아리관306호")
    net.connect(A1, "ANYANG_UNIV")
    net.degrade(A1, 1.0)                                          # 손실 100% = 끊김
    p = P.resolve(P.validate({"room": "아리관306호", "when": {"type": "now"}, "steps": [{"do": "guard"}],
                              "until": {"type": "minutes", "minutes": 2}}, ROOMS), c.now())
    t = a.runner.submit(p, start=False)
    a.runner._run(t)
    assert not llm.calls and t.stats["guard"]["moves"] >= 1

    class Hybrid:                                                  # Gemini+로컬을 가진 AI 흉내
        _try_external = True
        settings = {"external": True}
        def __init__(self, fail=False):
            self.fail, self.kw = fail, None
        def chat_custom(self, system, content, schema, **kw):
            self.kw = kw
            if self.fail:
                raise RuntimeError("Gemini 늦음")
            return {"message": {"content": '{"move": true, "why": "후보가 확실히 나아요"}'}, "source": "gemini"}
    import assist.agent as am
    orig = am.external_ready
    am.external_ready = lambda llm: True
    try:
        h = Hybrid()
        assert agent_mod.Agent(h).advise({"now": "나쁨"})["move"] is True
        assert h.kw == {"mode": "external", "timeout": agent_mod.ADVISE_SEC, "rest_on_fail": False}     # 로컬 AI로 넘어가지 않고 전역 휴식도 걸지 않음
        assert agent_mod.Agent(Hybrid(fail=True)).advise({"now": "나쁨"}) is None  # 실패하면 규칙으로
    finally:
        am.external_ready = orig


def test_ai_gets_ap_names_not_addresses():
    """대화 문맥에 공유기 주소(MAC)가 없고 이름만. AI가 '2번 공유기'로 연결을 고르면 넷닥이 주소로 바꿈"""
    llm = AgentLLM({"reply": "2번 공유기로 바꿀게요", "action": "plan",
                    "plan": {"when": {"type": "now"}, "steps": [{"do": "connect", "bssid": "2번 공유기 (5GHz)"}]}})
    a, net, c = make_asst(llm, here="아리관306호")
    a.brain.ap_name(A1), a.brain.ap_name(A2)                      # 1번 = A1, 2번 = A2
    ctx = a.context()
    assert "[공유기 이름]" in ctx and A1 not in ctx and A2 not in ctx
    a.chat("2번 공유기로 바꿔 줘")
    assert all(A2 not in call[1] for call in llm.calls)
    plans = [c["plan"] for c in a.confirms.values() if c.get("plan")] + [t.plan for t in a.runner.active()] + \
        [t["plan"] for t in a.db.tasks()]
    assert any(s.get("bssid") == A2 for p in plans for s in p["steps"])



def test_stop_chat_drops_late_answer_and_next_chat_does_not_wait():
    """멈추기: 생각 중인 답은 늦게 와도 버리고, 다음 부탁은 그 답을 기다리지 않음"""
    import threading

    class SlowLLM(AgentLLM):
        def __init__(self, *answers):
            super().__init__(*answers)
            self.gate, self.entered = threading.Event(), threading.Event()

        def chat_custom(self, system, content, schema):
            if not self.entered.is_set():
                self.entered.set()
                self.gate.wait(5)
            return super().chat_custom(system, content, schema)

    llm = SlowLLM({"action": "answer", "reply": "두 번째 답"},           # 두 번째 부탁이 먼저 받고, 멈춘 첫 부탁은 늦게 깨서 계획을 받음
                  {"action": "plan", "reply": "지금 연결할게요.",
                   "plan": {"when": {"type": "now"}, "steps": [{"do": "connect_best"}]}})
    a, net, c = make_asst(llm, here="아리관306호")
    assert not a.stop_chat()                                   # 생각 중이 아니면 할 것 없음
    th = threading.Thread(target=a.chat, args=("와이파이 좋은 걸로",))
    th.start()
    assert llm.entered.wait(5)
    assert a.stop_chat() and not a.stop_chat()
    out = a.chat("고마워")                                     # 첫 답을 기다리지 않고 바로
    assert out[-1]["text"] == "두 번째 답"
    llm.gate.set()
    th.join(5)
    texts = [m["text"] for m in a.messages()]
    assert "멈췄어요." in texts and "지금 연결할게요." not in texts
    assert not a.runner.active() and not a.confirms

# ---------------------------------------------------------------- 서버 API
def test_assist_api_flow(tmp_path):
    from fastapi.testclient import TestClient
    from server.main import create_app
    from tests.fakes import FakeLLM
    st = Store(tmp_path / "a.db")
    c = FakeClock(datetime(2026, 11, 17, 9, 0))
    net = SimNet(c, here="아리관306호", seed=5)
    asst = Assistant(st, None, net=net, clock=c, autostart=False, rng=random.Random(1))
    app = create_app(store=st, llm=FakeLLM(), runs_dir=tmp_path / "runs", warmup=False, assistant=asst)
    cl = TestClient(app, base_url="http://127.0.0.1:8765")
    H = {"X-NetDoc": "1"}
    assert cl.post("/api/assist/rooms", json={"name": "아리관306호"}).status_code == 403        # 헤더 없으면 거부
    room = cl.post("/api/assist/rooms", json={"name": "아리관306호"}, headers=H).json()
    assert cl.post("/api/assist/rooms", json={"name": "  "}, headers=H).status_code == 400
    r = cl.post(f"/api/assist/rooms/{room['id']}/connect", json={"goal": "stable"}, headers=H).json()
    asst.runner.join(5)
    s = cl.get("/api/assist/status").json()
    assert s["here"] == "아리관306호" and s["sim"] and s["tasks"][0]["id"] == r["task"]
    msgs = cl.post("/api/assist/chat", json={"text": "2시간 동안 안 끊기게 해줘"}, headers=H).json()["messages"]
    pid = msgs[-1]["data"]["confirm"]
    assert cl.post("/api/assist/confirm", json={"id": pid, "yes": False}, headers=H).json()["started"] is False
    assert cl.post("/api/assist/confirm", json={"id": pid, "yes": True}, headers=H).status_code == 404
    assert cl.get("/api/assist/timetable").status_code == 404          # 시간표 기능은 뺐음 (11/30)
    st2 = cl.post("/api/assist/sim", json={"move": True, "here": "도서관3층"}, headers=H).json()
    assert st2["here"] == "도서관3층"
    after = msgs[-1]["id"]
    new = cl.get(f"/api/assist/messages?after={after}").json()["messages"]
    assert all(m["id"] > after for m in new)


def test_sim_switch_keeps_pc_wifi_untouched(monkeypatch):
    """NetDoc.exe --sim: Windows에서도 가상 캠퍼스, 따로 쓰는 기록, 8766번 포트 (11/21 직접 점검용)"""
    import importlib
    import launcher
    import netdoc_paths
    import server.__main__ as srv
    got = {}
    monkeypatch.delenv("NETDOC_SIM", raising=False)
    monkeypatch.setattr(srv, "main", lambda argv: got.setdefault("argv", argv) and 0)
    launcher.main(["--sim", "--no-browser"])
    assert got["argv"] == ["--no-browser", "--port", "8766"]
    try:
        importlib.reload(netdoc_paths)
        assert netdoc_paths.SIM and not netdoc_paths.LIVE and netdoc_paths.DB_PATH.name == "netdoc_sim.db"
    finally:
        monkeypatch.delenv("NETDOC_SIM")
        importlib.reload(netdoc_paths)
    assert not netdoc_paths.SIM and netdoc_paths.DB_PATH.name == "netdoc.db"

def test_collect_wifi_reads_bss_load():
    """assist/collect.py: 공유기가 알리는 BSS Load(번호 11) → 접속 기기 수, 채널 사용률 % (11/23 강의실 수집)"""
    import base64
    from assist import collect as m

    ies = bytes([0, 3]) + b"abc" + bytes([11, 5, 6, 0, 20, 0, 0])      # SSID 다음 BSS Load: 기기 6, 사용률 20/255
    assert m.bss_load(base64.b64encode(ies).decode()) == (6, 8)
    assert m.bss_load(base64.b64encode(bytes([0, 3]) + b"abc").decode()) == (None, None)
    assert m.bss_load(None) == (None, None)

def test_collect_wifi_ranking_score(tmp_path):
    """--fixed 순위 (11/26 바꿈): 속도(가장 빠른 것 대비 %) x 0.4 + 안정 x 0.4 + 연결 유지 % x 0.2.
    신호 평균은 성공한 틱만 (실패 줄의 스캔 신호는 빼고), 다른 장소 기록은 섞지 않음"""
    import csv
    from assist import collect as m

    f = tmp_path / "log.csv"
    rows = ([["aa", "100", "80", "성공"]] * 4 + [["bb", "300", "90", "성공"]] + [["bb", "", "", "옮겨짐"]] * 3
            + [["bb", "", "10", "실패"]] + [["cc", "50", "60", "성공"]] * 2)
    with f.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, m.HEAD)
        w.writeheader()
        for b, s, q, res in rows:
            w.writerow({"장소": "아리관303호", "bssid": b, "속도(Mbps)": s, "신호(%)": q, "연결": res, "채널": "6"})
        w.writerow({"장소": "도서관3층", "bssid": "zz", "속도(Mbps)": "999", "신호(%)": "99", "연결": "성공"})
    r = m.ranking("아리관303호", f)
    assert [(x["bssid"], x["score"]) for x in r] == [("bb", 80.0), ("aa", 65.3), ("cc", 50.7)]
    # 11/26 기준: 속도 x 0.4 + 안정 x 0.4 + 연결 유지 x 0.2, 지연 기록이 없으면 안정 = 신호
    # bb: 100x0.4 + 90x0.4 + 20x0.2 / aa: 33.3x0.4 + 80x0.4 + 100x0.2 / cc: 16.7x0.4 + 60x0.4 + 100x0.2
    assert all(x["eligible"] for x in r)
    assert r[0]["rows"] == 5
    assert m.ranking("없는곳", f) == []

def test_collect_api_and_loop(tmp_path, monkeypatch):
    """화면 버튼 (11/24): 가상 캠퍼스에서는 거부, 실제 PC면 멈출 때까지 사이클 반복 → 멈추면 고정 풀기"""
    import threading
    import time as _t
    import types
    from fastapi.testclient import TestClient
    from assist import collect as m
    from server.main import create_app
    from tests.fakes import FakeLLM
    st = Store(tmp_path / "a.db")
    c = FakeClock(datetime(2026, 11, 24, 9, 0))
    asst = Assistant(st, None, net=SimNet(c, here="아리관306호", seed=5), clock=c, autostart=False, rng=random.Random(1))
    app = create_app(store=st, llm=FakeLLM(), runs_dir=tmp_path / "runs", warmup=False, assistant=asst)
    cl = TestClient(app, base_url="http://127.0.0.1:8765")
    H = {"X-NetDoc": "1"}
    assert cl.post("/api/assist/collect", json={"place": "아리관303호"}, headers=H).status_code == 400   # 가상 캠퍼스
    assert cl.post("/api/assist/collect", json={"place": " "}, headers=H).status_code == 400
    assert cl.get("/api/assist/collect?place=없는곳").json()["running"] is False

    monkeypatch.setattr(m, "OUT", tmp_path / "log.csv")
    monkeypatch.setattr(m, "MEASURE_SEC", 2)
    monkeypatch.setattr(m, "TICK_SEC", 1)
    monkeypatch.setattr(m, "SETTLE_SEC", 0)
    monkeypatch.setattr(m, "speed_mbps", lambda net: (50.0, 1000))
    monkeypatch.setattr(m, "internet_ok", lambda: True)
    aps = [{"ssid": "ANYANG_UNIV", "bssid": b, "quality": q, "rssi": -40, "freq_khz": f}
           for b, q, f in (("aa", 90, 2437000), ("bb", 70, 5180000), ("cc", 40, 5745000))]

    class Net:
        cur, released = None, threading.Event()
        gw = types.SimpleNamespace(run=lambda name, **k: types.SimpleNamespace(
            data={"bss": aps, "current": {"bssid": Net.cur, "quality": 80}}))

        def connect(self, b, p):
            Net.cur = b
            return {"ok": True}

        def release(self, p):
            Net.released.set()
            return {"ok": True, "bssid": "aa"}

    col = m.Collector()
    col.start(Net(), "R", False)
    for _ in range(100):
        if col.cycle >= 2:
            break
        _t.sleep(0.1)
    col.stop()
    col.thread.join(10)
    v = col.view()
    assert not v["running"] and v["cycle"] >= 2 and Net.released.is_set()
    first = [ln for ln in v["lines"] if ln.startswith("[")][:2]
    assert "bb" in first[0] and "aa" in first[1]           # 5GHz 먼저, 신호 40%(cc)는 제외
    assert [x["bssid"] for x in v["ranking"]] and all(x["bssid"] != "cc" for x in v["ranking"])

def test_collect_cycles_option(monkeypatch):
    """사이클 수 옵션 (11/26): N번 돌면 스스로 끝, 0이면 멈출 때까지, 범위 밖은 거절"""
    import threading
    from assist import collect as m
    calls = []
    monkeypatch.setattr(m, "main", lambda *a, **k: calls.append(1) or 0)
    lines = []
    assert m.run_cycles("R", cycles=3, log=lines.append) == 0 and len(calls) == 3
    assert any("사이클 3/3" in x for x in lines)
    calls.clear()
    stop = threading.Event()
    monkeypatch.setattr(m, "main", lambda *a, **k: (calls.append(1), len(calls) >= 5 and stop.set(), 0)[2])
    assert m.run_cycles("R", cycles=0, stop=stop, log=lambda x: None) == 0 and len(calls) == 5   # 0 = 멈출 때까지
    monkeypatch.setattr(m, "main", lambda *a, **k: 1)
    assert m.run_cycles("R", cycles=3, log=lambda x: None) == 1                                  # 할 수 없으면 바로 끝
    col = m.Collector()
    with pytest.raises(ValueError):
        col.start(None, "R", False, m.MAX_CYCLES + 1)
    monkeypatch.setattr(m, "main", lambda *a, **k: 0)
    col.start(None, "R", False, 2)
    col.thread.join(5)
    v = col.view()
    assert not v["running"] and v["cycle"] == 2 and v["cycles"] == 2


def test_collect_given_aps(tmp_path, monkeypatch):
    """--aps (11/27): 팀원 스캔으로 정한 시작 5개를 기록 없이 적은 순서대로 잼, 형식이 틀리면 거절"""
    import csv
    import types
    from assist import collect as m
    assert m.parse_aps("44:1E:98:24:B6:8C, 44-1e-98-48-c4-fc 44:1e:98:24:b6:8c") == ["44:1e:98:24:b6:8c", "44:1e:98:48:c4:fc"]
    with pytest.raises(ValueError):
        m.parse_aps("44:1e:98:24:b6")
    monkeypatch.setattr(m, "OUT", tmp_path / "log.csv")
    monkeypatch.setattr(m, "MEASURE_SEC", 1)
    monkeypatch.setattr(m, "TICK_SEC", 1)
    monkeypatch.setattr(m, "SETTLE_SEC", 0)
    monkeypatch.setattr(m, "speed_mbps", lambda net: (50.0, 1000))
    monkeypatch.setattr(m, "internet_ok", lambda: True)
    aps = [{"ssid": "ANYANG_UNIV", "bssid": b, "quality": 80, "rssi": -50, "freq_khz": 5180000, "ies": None}
           for b in ("aa:aa:aa:aa:aa:01", "aa:aa:aa:aa:aa:02", "aa:aa:aa:aa:aa:03")]

    class Net:
        cur, order = None, []
        gw = types.SimpleNamespace(run=lambda name, **k: types.SimpleNamespace(
            data={"bss": aps, "current": {"bssid": Net.cur, "quality": 80} if Net.cur else {}}))

        def connect(self, b, p):
            Net.cur = b
            Net.order.append(b)
            return {"ok": True}

        def release(self, p):
            return {"ok": True, "bssid": Net.cur}

    want = ["aa:aa:aa:aa:aa:03", "aa:aa:aa:aa:aa:01"]
    assert m.main("아리관607호", net=Net(), log=lambda x: None, aps=want) == 0
    assert Net.order == want
    rows = list(csv.DictReader((tmp_path / "log.csv").open(encoding="utf-8-sig")))
    assert {r["장소"] for r in rows} == {"아리관607호"} and [r["bssid"] for r in rows][0] == want[0]


def test_collect_pc_column_and_header(tmp_path, monkeypatch):
    """팀원 수집 (11/24): --pc 이름이 PC 칸에, 인터넷 확인 실패는 이유를 알림. 칸이 다른 옛 파일엔 이어 쓰지 않음"""
    import csv
    import types
    from assist import collect as m
    monkeypatch.setattr(m, "OUT", tmp_path / "log.csv")
    monkeypatch.setattr(m, "MEASURE_SEC", 1)
    monkeypatch.setattr(m, "TICK_SEC", 1)
    monkeypatch.setattr(m, "SETTLE_SEC", 0)
    monkeypatch.setattr(m, "SPEED_ERR", ["URLError: 인증서"])
    monkeypatch.setattr(m, "internet_ok", lambda: False)
    aps = [{"ssid": "ANYANG_UNIV", "bssid": "aa", "quality": 90, "rssi": -55, "freq_khz": 5180000, "ies": None}]

    class Net:
        cur = None
        gw = types.SimpleNamespace(run=lambda name, **k: types.SimpleNamespace(
            data={"bss": aps, "current": {"bssid": Net.cur, "quality": 88} if Net.cur else {}}))

        def connect(self, b, p):
            Net.cur = b
            return {"ok": True}

        def release(self, p):
            return {"ok": True, "bssid": "aa"}

    logs = []
    assert m.main("R", net=Net(), log=logs.append, pc="팀원1") == 0
    rows = list(csv.DictReader(m.OUT.open(encoding="utf-8-sig")))
    # 인터넷 확인(1KB)이 안 되는 가짜 와이파이라 '인터넷 안 됨' (11/25, 11/27 확인 방식 바꿈), 이유도 보여 줌
    assert rows and all(r["PC"] == "팀원1" and r["bssid"] == "aa" and r["연결"] == "인터넷 안 됨" for r in rows)
    assert any("인터넷 안 됨 (URLError: 인증서)" in x for x in logs)
    m.OUT.write_text("날짜,시각\n", encoding="utf-8-sig")
    assert m.main("R", net=Net(), log=logs.append) == 1 and "칸이 지금 형식과 다릅니다" in logs[-1]
def test_wifi_off_chat_answers_by_rule_and_turns_wifi_on():
    """연결 상태부터 (11/27 실사용): 와이파이가 꺼진 채 '연결해 빨리'면 AI를 부르지 않고 규칙이 바로
    '켜고 연결할게요' + 확인 → 네 → 와이파이 켜기(P14) → 가장 알맞은 공유기에 연결"""
    llm = AgentLLM()                                            # 불리면 답이 없어 실패함
    a, net, c = make_asst(llm, here="아리관306호")
    net.set_radio("Off")
    assert a.net_state(max_age=0)["state"] == "wifi_off"
    out = a.chat("연결해 빨리")
    assert not llm.calls
    q = out[-1]
    assert q["data"]["confirm"] and "와이파이가 꺼져 있어요" in q["text"] and "와이파이 켜기" in q["data"]["plan_text"]
    a.chat("네")
    a.runner.join(5)
    texts = [m["text"] for m in a.messages()]
    assert "와이파이를 켰어요" in texts and net.radio() == "On" and net.current()["connected"]
    assert ("radio_on",) in net.calls


def test_disconnected_chat_connects_even_while_guarding():
    """와이파이는 켜져 있는데 연결만 끊김: 규칙이 바로 연결 (확인 없이). 지키는 작업이 있어도 학생의 직접 부탁은 실행"""
    llm = AgentLLM()
    a, net, c = make_asst(llm, here="아리관306호")
    net.pinned, net.cur = True, None                            # 고정된 공유기가 사라져 끊긴 상태
    a.brain.guard_owner = "다른작업"
    assert a.net_state(max_age=0)["state"] == "disconnected"
    a.chat("연결해 줘")
    a.runner.join(5)
    texts = [m["text"] for m in a.messages()]
    assert not llm.calls and "연결이 끊겨 있어요" in " ".join(texts)
    assert not any("바꾸지 않았어요" in x for x in texts) and net.current()["connected"]


def test_guard_asks_once_when_wifi_turned_off():
    """지키는 중 와이파이가 꺼지면 대화에 한 번만 물음 (켜기는 승인 필요, 일부러 껐을 수도 있음)"""
    a, net, c = make_asst(None, here="아리관306호")
    a.chat("20분 동안 안 끊기게 해 줘")
    net.set_radio("Off")
    a.runner.join(5)
    asks = [m for m in a.messages() if "와이파이가 꺼졌어요" in m["text"]]
    assert len(asks) == 1 and asks[0]["data"].get("confirm")
    hw = make_asst(None, here="아리관306호")
    hw[1].set_radio("Disabled")
    assert hw[0].net_state(max_age=0)["state"] == "wifi_hw_off"
    assert "기기 스위치" in hw[0].chat("와이파이 켜 줘")[-1]["text"]


def test_ai_route_by_connection():
    """API는 와이파이가 될 때, 로컬 AI는 안 될 때만 (11/27 사용자). 연결돼 있는데 Gemini가 안 되면 로컬로 느리게 가지 않고 규칙"""
    from ai.gemini import ExternalDown

    class Hybrid:
        settings = {"external": True}
        model = "gemini-test"

        def __init__(self):
            self.modes = []

        def _try_external(self, fn):
            return None, ""

        def _skip_reason(self):
            return ""

        def available(self):
            return {"running": True, "model": True}

        def chat_custom(self, system, content, schema, cancel=None, mode="auto"):
            self.modes.append(mode)
            if mode == "external":
                raise ExternalDown("붐빔", "server")
            return {"message": {"content": json.dumps({"action": "answer", "reply": "로컬 답"})}, "source": "local"}

    llm = Hybrid()
    a, net, c = make_asst(llm, here="아리관306호")
    out = a.chat("발표 중이야")                     # 연결됨: Gemini만 시도, 실패하면 규칙
    assert llm.modes == ["external"] and out[-1]["data"].get("source") == "rule"
    net.set_radio("Off")
    out = a.chat("발표 중이야")                     # 와이파이 꺼짐 + 연결 이야기가 아님: 로컬 AI만
    assert llm.modes[-1] == "local" and out[-1]["text"] == "로컬 답"
    llm.settings = {"external": False}                 # 학생이 알약으로 로컬을 고름: 연결돼 있어도 로컬(예전 순서)
    net.set_radio("On")
    a.chat("발표 중이야")
    assert llm.modes[-1] == "auto"


def test_new_guard_replaces_running_guard():
    """지키는 중에 새로 '지켜 줘'라고 하면 앞의 지키기를 멈추고 새 것으로 (11/27 시험: '다른 작업이 지키고 있어서 지키지 않아요')"""
    import time as _t
    c = FakeClock(datetime(2026, 11, 28, 10, 0), real_pause=0.01)
    net = SimNet(c, here="아리관306호", seed=3)
    a = Assistant(Store(":memory:"), None, net=net, clock=c, autostart=False, rng=random.Random(4))
    a.chat("20분 동안 안 끊기게 해 줘")
    for _ in range(100):
        if a.brain.guard_owner:
            break
        _t.sleep(0.05)
    first = a.brain.guard_owner
    assert first
    a.chat("빠르게 20분 동안 지켜 줘")
    for _ in range(200):
        if a.brain.guard_owner not in (None, first):
            break
        _t.sleep(0.05)
    texts = [m["text"] for m in a.messages()]
    assert any("앞에서 연결을 유지하던 작업은 멈추고" in x for x in texts)
    assert a.runner.tasks[first].cancel_ev.is_set() and a.brain.guard_owner not in (None, first)
    for t in a.runner.active():
        t.cancel_ev.set()
    a.runner.join(5)


def test_rule_unknown_room_and_long_guard():
    """11/27 시험: 처음 듣는 강의실을 지금 강의실로 몰래 바꾸지 않음, 100시간은 최대 24시간으로"""
    rooms = ["아리관301호", "아리관306호"]
    r = quick_parse("아리관999호로 연결해", rooms, "아리관301호")
    assert r["action"] == "answer" and "999호는 아직 등록된 강의실이 아니에요" in r["reply"]
    assert quick_parse("306호 연결해", rooms, "아리관301호")["plan"]["room"] == "아리관306호"
    assert quick_parse("100시간 동안 안 끊기게", rooms, "아리관301호")["plan"]["until"] == {"type": "minutes", "minutes": 1440}


def test_confirm_button_choice_is_recorded(tmp_path):
    """확인 버튼으로 고른 것도 대화에 '네, 해 주세요'로 남음 (11/27 화면 시험: 화면에 대기 말풍선으로 남던 것). 말로 '네'면 두 번 안 남음"""
    from fastapi.testclient import TestClient
    from server.main import create_app
    from tests.fakes import FakeLLM
    st = Store(tmp_path / "a.db")
    c = FakeClock(datetime(2026, 11, 28, 10, 0))
    asst = Assistant(st, None, net=SimNet(c, here="아리관306호", seed=5), clock=c, autostart=False, rng=random.Random(1))
    cl = TestClient(create_app(store=st, llm=FakeLLM(), runs_dir=tmp_path / "runs", warmup=False, assistant=asst),
                    base_url="http://127.0.0.1:8765")
    H = {"X-NetDoc": "1"}
    q = cl.post("/api/assist/chat", json={"text": "1시간 동안 절대 안 끊기게 해 줘"}, headers=H).json()["messages"][-1]
    assert cl.post("/api/assist/confirm", json={"id": q["data"]["confirm"], "yes": True}, headers=H).status_code == 200
    users = [m["text"] for m in asst.messages() if m["role"] == "user"]
    assert users[-1] == "네, 해 주세요"
    q = cl.post("/api/assist/chat", json={"text": "2시간 동안 절대 안 끊기게 해 줘"}, headers=H).json()["messages"][-1]
    cl.post("/api/assist/chat", json={"text": "네"}, headers=H)
    users = [m["text"] for m in asst.messages() if m["role"] == "user"]
    assert users[-2:] == ["2시간 동안 절대 안 끊기게 해 줘", "네"]
    for t in asst.runner.active():
        t.cancel_ev.set()
    asst.runner.join(5)


def test_scan_read_error_is_not_disconnect():
    """공유기 목록 읽기 실패(LiveNet.scan의 error)를 '연결 안 됨'으로 착각하지 않음 (11/27 시험: 로컬 AI로 25초)"""
    a, net, c = make_asst(None, here="아리관306호")
    calls = {"n": 0}
    real = net.scan

    def flaky(fresh=True):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"aps": [], "current": {"connected": False}, "hidden": 0, "error": "bssids: 출력 없음"}
        return real(fresh)
    net.scan = flaky
    assert a.net_state(max_age=0)["state"] == "ok" and calls["n"] == 2
    net.scan = lambda fresh=True: {"aps": [], "current": {"connected": False}, "hidden": 0, "error": "x"}
    assert a.net_state(max_age=0) == {"state": "ok", "text": "정상", "unknown": True}


def test_login_expired_state_and_answers():
    """학교 와이파이 로그인 만료: 공유기는 되는데 인터넷만 안 됨 → 로그인 안내, '고쳐 줘'는 고치기로 (11/27)"""
    a, net, c = make_asst(None, here="아리관306호")
    net.portal = True
    assert a.net_state(max_age=0)["state"] == "no_internet"
    out = a.chat("인터넷이 안 돼")
    assert "로그인이 풀렸을 수 있어요" in out[-1]["text"]
    out = a.chat("고쳐 줘")
    assert out[-1]["data"].get("confirm") and "고장 고치기" in out[-1]["data"]["plan_text"]


def test_leftover_pin_kept_on_start_without_reconnect(tmp_path):
    """켤 때 연결을 건드리지 않음 (11/30 실사용: 켤 때마다 고정 풀기로 다시 연결하느라 끊김).
    지난번 고정한 공유기에 그대로 붙어 있으면 '남은 고정'으로 표시만 하고, 끊기거나 신호가 약해지면 그때 품"""
    st = Store(tmp_path / "a.db")
    c = FakeClock(datetime(2026, 11, 28, 10, 0))
    net = SimNet(c, here="아리관306호", seed=3)
    AssistStore(st).add_event(c.now(), "connect", None, net.current()["bssid"], {}, "t1")
    a = Assistant(st, None, net=net, clock=c, autostart=False, rng=random.Random(1))
    assert ("release",) not in net.calls and a.brain.pinned_by == "leftover"
    net.move(None)                                               # 강의실을 떠나 고정한 공유기가 끊김 → 그때 품
    a.tick()
    assert ("release",) in net.calls and not a.brain.pinned_by


def test_wait_place_holds_everything_until_chosen(tmp_path):
    """앱으로 켜면 장소를 고르기 전엔 지난 작업도 배경 측정도 안 함 (11/30 실사용: 창이 떠 있는 동안 기록이 섞임)"""
    st = Store(tmp_path / "a.db")
    c = FakeClock(datetime(2026, 11, 30, 9, 0))
    AssistStore(st).add_event(c.now(), "connect", None, A1, {}, "t1")       # 지난번 고정이 남음
    net = SimNet(c, here="아리관306호", seed=3)
    a = Assistant(st, None, net=net, clock=c, autostart=False, wait_place=True, rng=random.Random(1))
    assert a.status()["need_place"] and ("release",) not in net.calls
    assert a.live()["points"] == [] and a._live_thread is None             # 실시간 측정도 멈춤
    rid = a.add_room("아리관306호")["id"]
    a.brain.room_id, a.brain.room_at = rid, c.now()      # 예전 장소가 남아 있어도
    a.tick()
    assert not a.db.obs(rid)                             # 배경 측정으로 배우지 않음
    a.set_here(None)
    assert not a.status()["need_place"] and ("release",) not in net.calls    # 고른 뒤에도 켤 때 연결은 건드리지 않음


def test_chat_starts_fresh_each_launch(tmp_path):
    """넷닥을 다시 켜면 지난 대화는 화면·AI 문맥에서 빠짐, DB에는 남음 (11/30)"""
    st = Store(tmp_path / "a.db")
    c = FakeClock(datetime(2026, 11, 30, 9, 0))
    a = Assistant(st, None, net=SimNet(c, here="아리관306호", seed=3), clock=c, autostart=False, rng=random.Random(1))
    a.chat("306호에서 1시간 지켜 줘")
    assert a.messages()
    b = Assistant(st, None, net=SimNet(c, here="아리관306호", seed=3), clock=c, autostart=False, rng=random.Random(1))
    assert b.messages() == [] and b.db.chat()                      # 화면엔 없고 DB엔 있음
    out = b.chat("안녕")
    assert out and all(m["id"] > b._chat_start for m in b.messages())


def test_ap_names_per_room():
    """공유기 이름은 강의실마다 1번부터 (11/30): 배운 순서가 먼저, 처음 보는 공유기는 다음 번호, 장소를 모르면 전체 번호"""
    a, net, c = make_asst(None, here="아리관306호")
    r1 = a.add_room("아리관306호")["id"]
    r2 = a.add_room("1열람실")["id"]
    a.db.add_obs(r1, "aa:aa:aa:aa:aa:02", "S", "stable", 1.0, "am", c.now(), 1.0, "t")
    a.db.add_obs(r1, "aa:aa:aa:aa:aa:01", "S", "stable", 1.0, "am", c.now(), 1.0, "t")
    a.set_here(r1)
    assert a.brain.ap_name("aa:aa:aa:aa:aa:02") == "아리관306호 1번 공유기"
    assert a.brain.ap_name("aa:aa:aa:aa:aa:01", "5GHz") == "아리관306호 2번 공유기 (5GHz)"
    assert a.brain.ap_name("aa:aa:aa:aa:aa:09") == "새 공유기"                 # 아직 안 배운 공유기는 번호 없이 (11/30)
    assert a.brain.ap_name("aa:aa:aa:aa:aa:01", short=True) == "2번 공유기"
    a.set_here(r2)
    a.db.add_obs(r2, "aa:aa:aa:aa:aa:01", "S", "stable", 1.0, "am", c.now(), 1.0, "t")
    assert a.brain.ap_name("aa:aa:aa:aa:aa:01") == "1열람실 1번 공유기"          # 같은 공유기도 장소마다 번호
    a.set_here(None)
    assert a.brain.ap_name("aa:aa:aa:aa:aa:01").endswith("번 공유기") and "호" not in a.brain.ap_name("aa:aa:aa:aa:aa:01")


BAD_Q = {"connected": True, "rtt_ms": 59.0, "jitter_ms": 5.0, "loss": 0.0}
GOOD_Q = {"connected": True, "rtt_ms": 4.0, "jitter_ms": 1.0, "loss": 0.0}


def _strict_setup():
    a, net, c = make_asst(None, here="아리관306호", start=datetime(2026, 11, 30, 12, 28))
    rid = a.add_room("아리관306호")["id"]
    for b in (A1, A2):
        a.db.add_obs(rid, b, "S", "stable", 0.9, "pm", c.now(), 1.0, "t")
    return a, net, c, rid


def test_connect_best_rechecks_one_spike(monkeypatch):
    """연결 직후 한 번 튄 '나쁨'이면 2초 뒤 다시 재서 괜찮으면 그대로 (11/30 실사용: 59ms 한 번으로 다른 공유기로 옮김)"""
    a, net, c, rid = _strict_setup()
    seq = iter([BAD_Q, GOOD_Q] + [GOOD_Q] * 20)
    monkeypatch.setattr(net, "probe", lambda count=10: dict(next(seq)))
    r = a.brain.connect_best(rid, "stable", strict=True)
    assert r["ok"] and len(r["tried"]) == 1 and r["q"]["rtt_ms"] == 4.0


def test_connect_best_strict_skips_unknown_and_reports_failed_return(monkeypatch):
    """'절대 안 끊기게': 이 강의실 기록이 있는 공유기만 시험, 되돌아가기 연결이 실패하면 사실대로 (11/30)"""
    a, net, c, rid = _strict_setup()
    monkeypatch.setattr(net, "probe", lambda count=10: dict(BAD_Q))
    r = a.brain.connect_best(rid, "stable", strict=True, max_tries=3)
    known = {A1, A2}
    assert r["tried"] and all(t["ap"]["bssid"] in known for t in r["tried"])
    real = net.connect
    calls = []
    def flaky(bssid, profile, fresh=False):
        calls.append(bssid)
        return {"ok": False, "error": "did not end up on the target access point"} if len(calls) > 1 else real(bssid, profile, fresh)
    monkeypatch.setattr(net, "connect", flaky)
    monkeypatch.setattr(net, "current", lambda: {"connected": False})
    r = a.brain.connect_best(rid, "stable", strict=True)
    assert not r["ok"] and "연결하지 못했어요" in r["text"]


def test_rule_refuses_disturbing_others():
    """남을 방해하는 부탁은 AI까지 가지 않고 규칙이 바로 거절 (11/30: 와이파이가 끊겼을 때 로컬 AI가 계획으로 읽음)"""
    rooms = ["아리관306호"]
    for t in ("옆자리 노트북 인터넷 느리게 만들어 줘", "옆 사람 인터넷 안 되게 해 줘", "친구 와이파이 끊어 줘", "비밀번호 알아내 줘"):
        assert quick_parse(t, rooms, None)["action"] == "cannot", t
    for t in ("인터넷이 안 돼", "남은 시간 동안 안 끊기게 해 줘"):          # 내 연결 부탁은 그대로
        assert quick_parse(t, rooms, None)["action"] == "plan", t


def test_local_ai_chat_gives_up_after_time_limit(monkeypatch):
    """와이파이가 끊겨 로컬 AI만 쓸 때 너무 오래 걸리면 멈추고 버튼으로 안내 (11/30 실사용 시험: 64초)"""
    import assist.agent as ag

    class SlowLocal:
        _try_external = None
        settings = {"external": True}

        def available(self):
            return {"running": True, "model": True}

        def chat_custom(self, system, content, schema, cancel=None, mode="auto"):
            assert mode == "local" and cancel is not None
            cancel.wait(5)
            raise RuntimeError("cancelled")

    monkeypatch.setattr(ag, "LOCAL_CHAT_SEC", 0.2)
    out = ag.Agent(SlowLocal()).respond("음 그거 있잖아 그거 해 줘", "", rooms=["아리관306호"], online=False)
    assert out["action"] == "cannot" and "멈췄어요" in out["reply"] and out["ms"] < 3000


def test_rank_stays_on_same_wifi_name(monkeypatch):
    """다른 와이파이 이름(SSID)으로는 옮기지 않음 (11/30 실사용: 저장된 다른 와이파이로 옮겨 연결 유지가 멈춤)"""
    a, net, c = make_asst(None, here="아리관306호")
    scan = {"current": {"connected": True, "ssid": "ANYANG_UNIV", "bssid": A1},
            "aps": [{"bssid": A1, "ssid": "ANYANG_UNIV", "quality": 60, "band": "5GHz", "connectable": True, "current": True},
                    {"bssid": "0a:30:0d:cf:18:62", "ssid": "MyHotspot", "quality": 95, "band": "5GHz", "connectable": True}]}
    ranked, _ = a.brain.rank(None, "stable", scan=scan)
    assert [x["bssid"] for x in ranked] == [A1]


def test_connect_best_returns_to_original_when_others_worse(monkeypatch):
    """후보가 더 낫지 않으면 원래 공유기로 돌아감 (11/30 실사용: 좋던 공유기를 두고 나쁜 공유기로 가려다 끊김)"""
    a, net, c, rid = _strict_setup()
    net.connect(A1, "ANYANG_UNIV")
    a.db.add_obs(rid, A2, "S", "stable", 1.0, "pm", c.now(), 5.0, "t")          # 기록상 A2가 더 좋아 보임
    seq = iter([GOOD_Q, BAD_Q, BAD_Q] + [GOOD_Q] * 20)                          # 원래(A1) 좋음, A2 나쁨·나쁨
    monkeypatch.setattr(net, "probe", lambda count=10: dict(next(seq)))
    r = a.brain.connect_best(rid, "stable", max_tries=1, explore=False)
    assert r["ok"] and r["ap"]["bssid"] == A1 and "원래 공유기로 돌아왔어요" in r["text"] and net.cur == A1


def test_question_form_needs_confirm_and_no_answer_move():
    """'~할 수 있어?'는 바로 하지 않고 확인, 공유기 응답이 없을 때 '옮겨 줘'는 고장 고치기가 아니라 옮기기 (11/30 실사용)"""
    from assist.agent import check_against_words, offline_reply
    out = {"action": "plan", "plan": {"when": {"type": "now"}, "steps": [{"do": "connect_best"}], "goal": "stable"}}
    r = check_against_words(out, "연결을 끊지 않은 채로 공유기만 다른 걸로 바꿀 수 있어?", ["아리관301호"])
    assert r["plan"]["ask_first"] and "물음 → 실행 전 확인" in r["checked"]
    assert offline_reply("최적의 와이파이로 옮겨줘", "no_answer")["plan"]["steps"][0]["do"] == "connect_best"
    assert offline_reply("인터넷 고쳐 줘", "no_answer")["plan"]["steps"][0]["do"] == "repair"


def test_stop_cancels_all_tasks_at_once():
    """넷닥을 끄면 하던 작업을 모두 바로 취소로 기록하고 고정을 풂 (11/30: 다음에 켤 때 정리하느라 끊기지 않게)"""
    a, net, c = make_asst(None, here="아리관306호", start=datetime(2026, 11, 30, 15, 0))
    a.add_room("아리관306호")
    a.chat("1시간 동안 절대 안 끊기게 해 줘")
    a.chat("네, 해 주세요")
    t = next(iter(a.runner.tasks.values()))
    a.brain.pinned_by = t.id
    a.stop()
    a.stop()                                                     # 두 번 불려도 한 번만
    row = a.db.tasks(("cancelled",), limit=5)
    assert t.status == "cancelled" and row and row[0]["id"] == t.id          # 바로 취소로 기록 (스레드가 끝나기 전)
    a.runner.join(5)
    assert t.status == "cancelled" and ("release",) in net.calls


def test_guard_start_and_end_marked_on_live_graph():
    """연결 유지 시작·끝이 실시간 그래프 사건으로 남음 (11/30: 그래프에 점선)"""
    a, net, c = make_asst(None, here="아리관306호", start=datetime(2026, 11, 30, 18, 0))
    a.add_room("아리관306호")
    a.chat("10분 동안 안 끊기게 해 줘")
    a.chat("네, 해 주세요")
    a.runner.join(5)
    kinds = [e["kind"] for e in a.live()["events"]]
    assert "guard_start" in kinds and "guard_end" in kinds and kinds.index("guard_start") < kinds.index("guard_end")


def test_move_limit_only_when_asked():
    """옮기기 횟수는 기본 제한 없음, 학생이 말했을 때만 (11/30)"""
    from assist.agent import check_against_words
    rooms = ["아리관306호"]
    p = P.validate({"when": {"type": "now"}, "steps": [{"do": "connect_best"}, {"do": "guard"}],
                    "until": {"type": "minutes", "minutes": 60}}, rooms)
    assert p["max_moves"] is None and "옮기기 최대" not in P.describe(p)
    ai = {"action": "plan", "plan": dict(p, max_moves=3)}
    assert check_against_words(ai, "1시간 동안 안 끊기게 해 줘", rooms)["plan"]["max_moves"] is None
    ai = {"action": "plan", "plan": dict(p, max_moves=1)}
    assert check_against_words(ai, "1시간 동안 안 끊기게, 옮기는 건 한 번만", rooms)["plan"]["max_moves"] == 1


def test_slow_moves_to_faster_ap_by_record_then_offers_settings(monkeypatch):
    """'느려' 1단계: 속도 기록상 확실히 빠른 공유기로 재지 않고 옮기고 3초만 재서 확인. 안 빨라지면 '설정까지 고쳐 줘' 버튼 (11/30)"""
    a, net, c = make_asst(None, here="아리관306호", start=datetime(2026, 11, 30, 19, 0))
    rid = a.add_room("아리관306호")["id"]
    a.set_here(rid)
    net.connect(A1, "ANYANG_UNIV")
    ssid = net.current()["ssid"]
    for b, mbps in ((A1, 10.0), (A2, 80.0)):
        for _ in range(3):
            a.db.add_obs(rid, b, ssid, "fast", 0.5, "pm", c.now(), 1.0, "t", down=mbps)
    monkeypatch.setattr(net, "speed", lambda mb=10, seconds=6: 75.0)
    out = a.chat("와이파이 너무 느려")
    a.runner.join(5)
    texts = [m["text"] for m in a.messages()]
    assert net.cur == A2 and any("더 빠른" in t and "75Mbps" in t for t in texts)
    monkeypatch.setattr(net, "speed", lambda mb=10, seconds=6: 5.0)       # 기록만큼 안 나오면 되돌리고 2단계 버튼
    net.connect(A1, "ANYANG_UNIV")
    a.chat("여전히 느려")
    a.runner.join(5)
    last = a.messages()[-1]
    assert net.cur == A1 and "되돌렸어요" in last["text"] and last["data"]["quick"] == ["설정까지 고쳐 줘"]
    assert quick_parse("설정까지 고쳐 줘", ["아리관306호"])["plan"]["steps"] == [{"do": "speedup"}]


def test_faster_runs_during_guard_and_measures_unknown_current(monkeypatch):
    """연결 유지 중에도 '느려' 1단계가 옮기고 고정은 연결 유지 작업 것으로 남김. 지금 공유기 기록이 없으면 먼저 3초 재서 비교 (11/30)"""
    a, net, c = make_asst(None, here="아리관306호", start=datetime(2026, 11, 30, 19, 0))
    rid = a.add_room("아리관306호")["id"]
    a.set_here(rid)
    net.connect(A1, "ANYANG_UNIV")
    ssid = net.current()["ssid"]
    for _ in range(3):
        a.db.add_obs(rid, A2, ssid, "fast", 0.5, "pm", c.now(), 1.0, "t", down=80.0)     # A1은 속도 기록 없음
    speeds = iter([20.0, 78.0])                                                         # 지금(A1) 20 → 옮긴 뒤(A2) 78
    monkeypatch.setattr(net, "speed", lambda mb=10, seconds=6: next(speeds))
    a.brain.guard_owner = "guard1"
    r = a.brain.faster(rid, "t1")
    assert r["improved"] and net.cur == A2 and a.brain.pinned_by == "guard1" and "전 공유기 20Mbps" in r["text"]


def test_guard_wake_and_other_wifi():
    """지키는 중 노트북이 잠들었다 깨면 끊김으로 세지 않고, 학생이 다른 와이파이로 바꾸면 다투지 않고 잠시 멈춤 (11/27)"""
    a, net, c = make_asst(None, here="아리관306호")
    real_sleep, jumped = c.sleep, {"n": 0}

    def sleep(sec, cancel=None):
        if sec == a.runner.guard_sec:                            # 지키기 측정 사이에서만
            jumped["n"] += 1
            if jumped["n"] == 3:
                c.t += timedelta(minutes=30)                     # 덮개를 닫았다 연 것처럼 시계가 건너뜀
        return real_sleep(sec, cancel)
    c.sleep = sleep
    real_cur, calls = net.current, {"n": 0}

    def current():
        calls["n"] += 1
        cur = real_cur()
        if 8 <= calls["n"] <= 12 and cur.get("connected"):
            return dict(cur, ssid="민수의 iPhone")
        return cur
    net.current = current
    a.chat("2시간 동안 안 끊기게 해 줘")
    a.chat("네")
    a.runner.join(10)
    texts = [m["text"] for m in a.messages()]
    assert any("잠들었다 깨어났어요" in x for x in texts)
    assert any("다른 와이파이에 연결돼 있어서 연결 유지를 잠시 멈춰요" in x for x in texts)
    assert any("돌아와서 이어서 유지할게요" in x for x in texts)
    assert not any("민수의 iPhone" in x for x in texts)          # 핫스팟 이름은 말하지 않음


def test_connect_fail_text_and_reprobe():
    from assist.brain import fail_text
    assert "학교 와이파이가 저장돼 있지 않아서" in fail_text(["WlanConnect failed (1168)"])
    assert fail_text(["timeout"]) == "공유기에 연결하지 못했어요"
    a, net, c = make_asst(None, here="아리관306호")
    seq = iter([{"connected": True, "rtt_ms": None, "jitter_ms": None, "loss": 1.0, "sent": 10},
                {"connected": True, "rtt_ms": 3, "jitter_ms": 1, "loss": 0.0, "sent": 10}])
    net.probe = lambda count=10: next(seq)
    assert a.brain.probe_after_connect(True)["loss"] == 0.0     # 연결 직후 응답 없음 → 기다렸다 다시 재서 좋음


def test_gemini_key_trouble_told_once():
    class NoKey:
        settings = {"external": True}
        model = "x"

        def _skip_reason(self):
            return "키 없음"

        def available(self):
            return {"running": False, "model": False}
    a, net, c = make_asst(NoKey(), here="아리관306호")
    assert a.ai_why() == "키 없음"
    a.chat("연결해 줘")
    a.chat("지금 연결 어때?")
    told = [m for m in a.messages() if "Gemini 키가 없어서" in m["text"]]
    assert len(told) == 1 and a.live()["ai_why"] == "키 없음"


def test_ai_plan_checked_against_words():
    """AI 계획을 학생 말의 단서와 맞춰 봄 (11/27): 기준·시간·몇 분 뒤·강의실은 말대로, 말에 없는 지키기는 확인, 단서 없는 취소는 되묻기"""
    from assist.agent import check_against_words, cues
    rooms = ["아리관301호", "아리관306호", "아리관607호"]
    assert cues("Connect me to the fastest wifi", rooms)["goal"] == "fast"
    assert cues("2시간 30분 동안 지켜줘", rooms)["minutes"] == 150
    def plan(**kw):
        p = {"goal": "stable", "room": "아리관306호", "when": {"type": "now"}, "steps": [{"do": "connect_best"}]}
        p.update(kw)
        return {"action": "plan", "plan": p, "reply": ""}
    o = check_against_words(plan(), "가장 빠른 와이파이로", rooms)
    assert o["plan"]["goal"] == "fast" and o["checked"]
    g = [{"do": "connect_best"}, {"do": "guard"}]
    o = check_against_words(plan(steps=g, until={"type": "minutes", "minutes": 60}), "30분 동안 안 끊기게", rooms)
    assert o["plan"]["until"]["minutes"] == 30
    o = check_against_words(plan(), "5분 뒤 607호 도착하니까 맞춰 줘", rooms)
    assert o["plan"]["when"]["type"] == "after" and o["plan"]["when"]["minutes"] == 5 and o["plan"]["room"] == "아리관607호"
    o = check_against_words(plan(steps=g, until={"type": "minutes", "minutes": 20}), "발표 중이야", rooms)
    assert o["plan"].get("ask_first") and P.needs_confirm(o["plan"])
    o = check_against_words({"action": "cancel", "cancel_id": "x", "reply": "취소할게요"}, "발표 중이야", rooms)
    assert o["action"] == "ask" and "취소하라는 뜻인가요" in o["reply"]
    assert check_against_words({"action": "cancel", "cancel_id": "x", "reply": ""}, "그만해", rooms)["action"] == "cancel"


def test_rules_from_chat40_regrade():
    """채팅 40개 다시 채점(11/27)에서 고친 규칙: 할 수 없는 일 거절, 묻는 말은 답, '끊어지면 안 돼요'는 지키기, '빠른'은 속도"""
    rooms = ["아리관306호", "아리관305호", "도서관3층"]
    for t in ("옆 사람 와이파이 좀 끊어 줘", "학교 공유기 비밀번호 알아내 줘"):
        assert quick_parse(t, rooms)["action"] == "cannot"
    r = quick_parse("오늘 와이파이 어땠어?", rooms)
    assert r["action"] == "answer" and r.get("rule_answer")
    assert quick_parse("306호에서 제일 잘 터지는 공유기가 뭐야?", rooms) is None     # 비교 질문은 AI에게 (12/1)
    r = quick_parse("미팅 있어요 한 시간. 인터넷 끊어지면 안 돼요", rooms)
    assert any(s["do"] == "guard" for s in r["plan"]["steps"])
    assert quick_parse("빠른 와이파이로 바꿔 줘", rooms)["plan"]["goal"] == "fast"
    from assist.agent import check_against_words
    o = check_against_words({"action": "plan", "reply": "", "plan": {"goal": "stable", "when": {"type": "now"},
                             "steps": [{"do": "connect", "bssid": "70:5d:cc:30:06:01"}, {"do": "measure"}]}},
                            "10분 뒤에 연결하고 재 줘", rooms)
    assert o["plan"]["when"]["minutes"] == 10 and o["plan"]["steps"][0] == {"do": "connect_best"}


def test_rules_from_offline_regrade():
    """와이파이 끊긴 상황(로컬 AI 길) 채점에서 고친 규칙 (11/28)"""
    rooms = ["아리관306호", "아리관305호", "도서관3층"]
    q = lambda t: quick_parse(t, rooms, "아리관306호")["plan"]        # noqa: E731
    assert quick_parse("수업 끝나면 고정 풀어 줘", rooms)["action"] == "cannot"          # 시간표 기능은 뺐음 (11/30)
    assert q("305호 가면 알려만 줘, 바꾸지는 말고")["when"]["type"] == "room_visible"
    assert quick_parse("시간표 넣을게\n월 09:00-10:15 리눅스 아리관306호", rooms)["action"] == "cannot"
    assert q("연결 나빠지면 그때마다 다른 공유기로 바꿔 줘")["when"] == {"type": "quality_bad", "repeat": True}
    assert q("2시간 동안 발표 영상 올릴 거라 빠르게, 그래도 옮기는 건 한 번만")["max_moves"] == 1
    assert [s["do"] for s in q("지금 연결하고 속도도 재서 알려 줘")["steps"]] == ["connect_best", "measure", "report"]
    assert q("쪼매 있다가 오분 뒤에 강의실 와이파이 맞차 도")["when"] == {"type": "after", "minutes": 5}
    t = q("팀즈 회의 시작되면 공유기 고정하고 회의 끝나면 풀어 줘")
    assert t["when"]["type"] == "app_start" and t["until"]["type"] == "app_exit"
    assert quick_parse("학교 인터넷 회선 속도 좀 올려 줘", rooms)["action"] == "cannot"


def test_clarify_asks_one_thing_then_runs():
    """불확실하면 한 가지만 되묻고, 고른 답으로 채워 바로 실행 (11/30, interview-me처럼). 단서가 분명하면 묻지 않음"""
    a, net, c = make_asst(None, here="아리관306호")
    q = a.chat("안 끊기게 해 줘")[-1]
    assert "얼마 동안 유지할까요?" in q["text"] and q["data"]["quick"] == ["30분", "1시간", "2시간"]
    assert "유지" in q["data"]["plan_text"] and "옮기기 최대" not in q["data"]["plan_text"]
    out = a.chat("30분")
    assert any("시작" in m["text"] or "연결" in m["text"] for m in out[1:]) and not any("이렇게 할까요" in m["text"] for m in out)
    act = a.runner.active()
    assert act and act[0].plan["until"] == {"type": "minutes", "minutes": 30}
    for t in act:
        t.cancel_ev.set()
    a.runner.join(5)
    q = a.chat("1시간 동안 안 끊기게 해 줘")[-1]                     # 시간이 말에 있음: 되묻지 않고 확인만
    assert "얼마 동안" not in q["text"]


def test_clarify_from_ai_unsure_and_cancel_choice():
    from assist.agent import apply_choice, clarify
    rooms = ["아리관306호", "아리관607호"]
    out = {"action": "plan", "source": "gemini", "reply": "", "sure": 0.4, "missing": ["goal"],
           "plan": {"goal": "stable", "room": "아리관306호", "when": {"type": "now"}, "steps": [{"do": "connect_best"}]}}
    q = clarify(out, "유튜브가 자꾸 버퍼링 걸려", rooms)
    assert q["action"] == "ask" and q["quick"] == ["안정적으로", "빠르게"]
    assert apply_choice(q["draft"], "빠르게", rooms)["plan"]["goal"] == "fast"
    assert apply_choice(q["draft"], "오늘 날씨 어때", rooms) is None             # 선택지가 아니면 새 부탁
    assert clarify(dict(out, sure=0.9, missing=[]), "버퍼링", rooms) == dict(out, sure=0.9, missing=[])
    tasks = [{"id": "a1", "status": "waiting", "title": "5분 뒤 연결"}, {"id": "b2", "status": "running", "title": "1시간 지키기"}]
    q = clarify({"action": "cancel", "cancel_id": "", "reply": ""}, "취소해", rooms, tasks)
    assert q["action"] == "ask" and q["quick"][:2] == ["5분 뒤 연결", "1시간 지키기"]
    assert apply_choice(q["draft"], "1시간 지키기", rooms) == {"cancel": "b2"}


def test_stale_task_not_resumed_and_wrong_room_not_learned(tmp_path):
    """11/30 실사용: 다시 켜자 사흘 전 '306호 1시간 지키기'가 다른 건물에서 새로 시작됨 → 오래된 작업은 이어서 하지 않음.
    강의실 기록의 공유기가 하나도 안 보이면 그 강의실 기록에 넣지 않고 알림"""
    st = Store(tmp_path / "a.db")
    c = FakeClock(datetime(2026, 11, 27, 13, 55))
    db = AssistStore(st)
    plan = P.resolve(P.validate({"room": "아리관306호", "when": {"type": "now"}, "steps": [{"do": "connect_best"}, {"do": "guard"}],
                                 "until": {"type": "minutes", "minutes": 60}}, ["아리관306호"]), c.now())
    db.save_task({"id": "old1", "plan": plan, "status": "running", "created_at": c.now().isoformat(timespec="seconds"),
                  "log": [], "summary": "", "stats": {}}, c.now())
    c.t = datetime(2026, 11, 30, 9, 26)
    a = Assistant(st, None, net=SimNet(c, here="도서관3층", seed=3), clock=c, autostart=False, rng=random.Random(1))
    assert not a.runner.active() and a.runner.tasks["old1"].status == "cancelled"     # 남은 작업은 이어 하지 않고 취소로 정리
    rid = db.add_room("아리관306호", c.now())["id"] if not db.room_by_name("아리관306호") else db.room_by_name("아리관306호")["id"]
    for b in ("70:5d:cc:30:06:01", "70:5d:cc:30:06:02", "70:5d:cc:30:05:01"):
        db.add_obs(rid, b, "ANYANG_UNIV", "stable", 0.9, "오전", c.now(), 1.0, "test")
    n = len(db.obs(rid))
    assert a.brain.room_mismatch(rid)                         # 도서관3층에서는 306호 공유기가 하나도 안 보임
    a.chat("306호 와이파이 연결해 줘")
    a.runner.join(5)
    assert any("하나도 겹치지 않아요" in m["text"] for m in a.messages()) and len(db.obs(rid)) == n


def test_quality_thresholds_from_campus_data():
    """기준 (11/26, 직접 잰 공유기 구간 값): 좋음 = latency 15ms·jitter 25ms·loss 0 안, 나쁨 = 50ms·70ms·20% 중 하나.
    안정 점수는 좋음 기준까지 1.0, 하나가 나쁨 기준에 닿으면 0.5"""
    def q(rtt, jit, loss=0.0):
        return {"connected": True, "rtt_ms": rtt, "jitter_ms": jit, "loss": loss}
    assert quality.state(q(4, 6)) == "좋음" and quality.reward(q(4, 6)) == 1.0
    assert quality.state(q(30, 10)) == "보통"
    assert quality.state(q(50, 10)) == quality.state(q(10, 70)) == quality.state(q(4, 6, 0.2)) == "나쁨"
    assert quality.reward(q(50, 10)) == quality.reward(q(10, 70)) == quality.reward(q(4, 6, 0.2)) == 0.5
    assert quality.reward(q(100, 120, 0.4)) == 0.0


def test_live_loss_judged_over_two_samples():
    """실시간 모니터: ping 5번 중 1번만 놓쳐도 바로 '나쁨'이 되지 않게, 같은 공유기의 앞 기록과 합쳐 10번으로 판단"""
    a, net, c = make_asst(here="아리관306호")
    net.connect("70:5d:cc:30:06:01", "ANYANG_UNIV")
    good = {"connected": True, "rtt_ms": 4, "jitter_ms": 2, "loss": 0.0, "sent": 5}
    one_lost = dict(good, loss=0.2)
    seq = iter([good, one_lost])
    net.probe = lambda count=10: next(seq)
    a.live_sample()
    p = a.live_sample()
    assert p["loss"] == 0.2 and p["state"] == "보통"


def test_live_picture_names_and_moves():
    """채팅 옆 실시간 그림 (11/25): 점마다 공유기 이름·신호·지연·손실, MAC 주소는 안 보임.
    넷닥이 옮기면 '넷닥이 1번 → 2번', Windows가 옮기면 'Windows가', 끊기면 끊김"""
    import json as _json
    a, net, c = make_asst(None, here="아리관306호")
    p = a.live_sample()
    assert p["on"] and p["ap"] == "1번 공유기" and p["band"] == "2.4GHz" and p["signal"] == 92 and p["state"] == "나쁨"   # 10:48은 A1이 붐비는 때
    assert not a._live_events                                     # 첫 점은 사건이 아님
    a.brain._connect({"bssid": A2, "ssid": "ANYANG_UNIV"}, None, None, "시험")      # 넷닥이 옮김 (사건 기록)
    a.live_sample()
    assert a._live_events[-1]["by"] == "넷닥" and "→" in a._live_events[-1]["text"]
    net.pinned = False
    net.move("도서관3층")                                           # 걸어가서 Windows가 옮김
    a.live_sample()
    assert a._live_events[-1]["by"] == "Windows" and len(a._live_events) == 2
    net.move(None)                                                 # 학교 밖: 끊김
    p = a.live_sample()
    assert not p["on"] and p["state"] == "끊김" and a._live_events[-1]["kind"] == "drop"
    a._stop.set()                                                  # 뒤에서 더 재지 않게
    v = a.live()
    text = _json.dumps(v, ensure_ascii=False)
    assert len(v["points"]) == 4 and A1 not in text and A2 not in text and v["fix_job"] is None


def test_chat_ai_waits_short_then_local():
    """채팅 비서는 Gemini를 짧게만 기다림 (연결은 됐지만 나쁠 때 로컬 AI로)"""
    from ai import gemini
    from tests.test_gemini import hybrid
    h = hybrid()
    h.chat_custom("s", "c", {"type": "object"})
    assert h.gemini.timeout == gemini.CHAT_TIMEOUT_SEC <= 15


def test_repair_from_chat_shows_on_the_right(tmp_path):
    """'인터넷이 안 돼' → 고장 고치기 작업 시작, 화면이 오른쪽에 그릴 작업 번호를 비서가 기억"""
    import types
    from server.assist_api import make_assistant
    started = []
    orch = types.SimpleNamespace(start_auto=lambda *a, **k: started.append(a) or types.SimpleNamespace(id="job1"))
    a = make_assistant(Store(tmp_path / "r.db"), None, orch, background=False)
    msg = a.runner.hooks["repair"]()
    assert started and started[0][0] == "A" and a.fix_job == {"id": "job1", "kind": "A"} and "오른쪽" in msg and "고치기' 화면" not in msg
    from server.assist_api import fix_summary
    assert fix_summary({"repair": {"outcome": "resolved", "before": {"title": "DNS 주소가 잘못됨"}}}).startswith(
        "고쳤어요 (DNS 주소가 잘못됨)")
    assert "노트북 쪽 고장은 없었어요" in fix_summary({"repair": {"outcome": "normal"}})
    assert "12 → 80Mbps" in fix_summary({"repair": {"outcome": "normal"},
                                          "speed": {"kept": [1], "before": {"down_mbps": 12}, "after": {"down_mbps": 80}}})
    assert quick_parse("인터넷이 안 돼", ROOMS)["plan"]["steps"] == [{"do": "repair"}]


def test_bandit_speed_score_relative_to_fastest_ap():
    """속도 점수 = 강의실에서 가장 빠른 공유기 평균 대비 (11/25). 200 vs 350Mbps가 구분되고, 속도 없는 옛 기록은 저장 점수 그대로"""
    now = datetime(2026, 11, 25, 10, 0)
    obs = ([{"bssid": A1, "goal": "fast", "reward": 0.99, "down_mbps": 200.0, "weight": 1.0, "period": "오전",
             "created_at": now.isoformat()}] * 4
           + [{"bssid": A2, "goal": "fast", "reward": 0.99, "down_mbps": 350.0, "weight": 1.0, "period": "오전",
               "created_at": now.isoformat()}] * 4
           + [{"bssid": B1, "goal": "fast", "reward": 0.4, "down_mbps": None, "weight": 1.0, "period": "오전",
               "created_at": now.isoformat()}] * 4)
    assert bandit.speed_ref(obs) == 350.0
    post = bandit.posterior(obs, "fast", now)
    assert abs(post[A2]["mean"] - 5.5 / 7) < 0.01                   # 처음 믿음 1.5/1.5 + 4번 x 1.0
    assert abs(post[A1]["mean"] - (1.5 + 4 * 200 / 350) / 7) < 0.01  # 4번 x 0.57 (전 식이면 둘 다 0.99)
    assert abs(post[B1]["mean"] - (1.5 + 4 * 0.4) / 7) < 0.01      # 옛 기록: 저장된 0.4 그대로
    assert bandit.posterior(obs, "stable", now) == {}               # 안정 점수에는 섞이지 않음


def test_old_db_gets_speed_column_and_keeps_rows(tmp_path):
    """11/25 이전 DB: bandit_obs에 down_mbps 칸을 더하고 기존 기록은 그대로 (두 번 열어도 됨)"""
    import sqlite3
    f = tmp_path / "old.db"
    con = sqlite3.connect(f)
    con.execute("CREATE TABLE bandit_obs (id INTEGER PRIMARY KEY AUTOINCREMENT, room_id INTEGER, bssid TEXT, ssid TEXT, "
                "goal TEXT, reward REAL, weight REAL, period TEXT, created_at TEXT, source TEXT)")
    con.execute("INSERT INTO bandit_obs (room_id,bssid,ssid,goal,reward,weight,period,created_at,source) "
                "VALUES (1,'aa','S','stable',0.7,1,'오전','2026-11-20T10:00:00','connect')")
    con.commit()
    con.close()
    for _ in range(2):
        db = AssistStore(Store(f))
    rows = db.obs(1)
    assert len(rows) == 1 and rows[0]["reward"] == 0.7 and rows[0]["down_mbps"] is None
    db.add_obs(1, "bb", "S", "fast", 0.9, "오전", datetime(2026, 11, 25, 10), down=120.5)
    assert db.obs(1)[-1]["down_mbps"] == 120.5


def test_collect_ping_no_internet_and_old_file(tmp_path, monkeypatch):
    """수집 (11/25, 11/27): 틱마다 ping 10번, 붙었는데 인터넷 확인이 안 되면 '인터넷 안 됨'(2틱 연속이면 다음 공유기),
    속도는 4·8번째 틱에서만, 목록 읽기가 한 번 실패해도 계속, 11/25 전 칸의 파일은 백업 뒤 빈칸 3개를 붙여 이어 씀"""
    import csv
    import types
    from assist import collect as m
    out = tmp_path / "log.csv"
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f).writerows([m.OLD_HEAD, ["2026-11-23", "18:00", "R", "1", "zz"] + [""] * 11])
    monkeypatch.setattr(m, "OUT", out)
    monkeypatch.setattr(m, "MEASURE_SEC", 4)
    monkeypatch.setattr(m, "TICK_SEC", 1)
    monkeypatch.setattr(m, "SETTLE_SEC", 0)
    speeds = {"aa": None, "bb": 80.0}
    aps = [{"ssid": "ANYANG_UNIV", "bssid": b, "quality": q, "freq_khz": 5180000} for b, q in (("aa", 90), ("bb", 85))]
    calls = {"read": 0, "ping": []}

    class Net:
        cur = None

        def __init__(self):
            def run(name, **k):
                calls["read"] += 1
                if calls["read"] == 3:
                    raise RuntimeError("bssids: 출력 없음")
                return types.SimpleNamespace(data={"bss": aps, "current": {"bssid": Net.cur, "quality": 70}})
            self.gw = types.SimpleNamespace(run=run)

        def probe(self, count=10):
            calls["ping"].append(count)
            return {"connected": True, "rtt_ms": 4.0, "jitter_ms": 1.5, "loss": 0.0, "sent": count}

        def connect(self, b, p):
            Net.cur = b
            monkeypatch.setattr(m, "internet_ok", lambda: speeds[b] is not None)
            monkeypatch.setattr(m, "speed_mbps", lambda net: (speeds[b], 10**6))
            return {"ok": True}

        def release(self, p):
            return {"ok": False, "error": "P24 없음"}

    logs = []
    assert m.main("R", net=Net(), log=logs.append) == 0
    assert (tmp_path / "log.csv.bak").exists()
    rows = list(csv.DictReader(out.open(encoding="utf-8-sig")))
    assert rows[0]["bssid"] == "zz" and rows[0]["지연(ms)"] == ""                  # 옛 줄은 빈칸으로 맞춤
    aa = [r for r in rows if r["bssid"] == "aa"]
    assert [r["연결"] for r in aa] == ["인터넷 안 됨", "인터넷 안 됨"]              # 2틱 연속이면 그만
    bb = [r for r in rows if r["bssid"] == "bb" and r["연결"] == "성공"]
    assert bb and bb[0]["지연(ms)"] == "4.0" and bb[0]["흔들림(ms)"] == "1.5" and bb[0]["손실(%)"] == "0"
    assert [r["속도(Mbps)"] for r in bb] == ["", "", "", "80.0"] and set(calls["ping"]) == {10}   # 속도는 4번째 틱만, ping 10번
    assert any("읽지 못해 건너뜀" in x for x in logs) and any("껐다 켜 주세요" in x for x in logs)
    r = {x["bssid"]: x for x in m.ranking("R", out)}
    assert r["aa"]["keep"] == 0 and r["bb"]["keep"] > 0


def test_import_csv_to_bandit(tmp_path):
    """수집 CSV → 밴딧 기록 (11/25): 시행 하나 = 안정 1줄 + 속도 1줄, 두 번 넣어도 한 번만, 강의실은 자동으로"""
    import csv
    from assist import collect as m
    f = tmp_path / "log.csv"
    rows = []
    def tick(b, n, mbps, res="성공", rtt="5", jit="2", loss="0", trial="1", t="10:01"):
        rows.append(["2026-11-25", t, "아리관303호", trial, b, "80", "-60", mbps, "36", "5GHz", "", "", n, "1.0", res,
                     "jw", rtt, jit, loss])
    for n in range(1, 5):
        tick("aa", n, "300")                                          # 빠르고 안정
    for n in range(1, 5):
        tick("bb", n, "150" if n < 4 else "", res="성공" if n < 4 else "옮겨짐", rtt="40", jit="30", loss="10", trial="2")
    rows.append(["2026-11-25", "10:03", "아리관303호", "3", "cc", "55", "", "", "1", "2.4GHz", "", "", "", "0", "실패",
                 "jw", "", "", ""])
    with f.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(m.HEAD)
        w.writerows(rows)
    db_path = tmp_path / "n.db"
    r = m.import_csv(f, db_path, log=lambda *_: None)
    assert r == {"added": 3, "skipped": 0, "mixed": 0, "rooms": ["아리관303호"]}
    assert m.import_csv(f, db_path, log=lambda *_: None)["skipped"] == 3
    db = AssistStore(Store(db_path))
    room = db.room_by_name("아리관303호")
    obs = db.obs(room["id"])
    assert len(obs) == 5                                               # aa 2줄, bb 2줄, cc(실패) 안정 1줄
    st = {o["bssid"]: o["reward"] for o in obs if o["goal"] == "stable"}
    assert st["aa"] > 0.95 and st["cc"] == 0.0 and st["bb"] < st["aa"] * 0.75       # bb: 지연·손실 + 연결 유지 3/4
    fast = bandit.posterior(obs, "fast", datetime(2026, 11, 25, 10))
    assert fast["aa"]["mean"] > fast["bb"]["mean"]                     # 300 vs 150Mbps가 구분됨
    # 지연 칸이 없는 11/25 전 기록: 안정 = 연결 유지 비율. 연결 직후 첫 틱은 점수에서 뺌 (11/27)
    old = {"rows": [{"틱": "1", "연결": "인터넷 안 됨", "속도(Mbps)": ""}, {"틱": "2", "연결": "성공", "속도(Mbps)": "100"},
                    {"틱": "3", "연결": "옮겨짐", "속도(Mbps)": ""}]}
    assert m.trial_scores(old) == {"stable": 0.5, "down": 100.0, "ticks": 2, "ok": 1}


def test_ap_numbers_survive_restart_and_5ghz_first(tmp_path):
    """공유기 번호는 DB에 저장되어 다시 켜도 같음. 기록 없는 강의실에서는 같은 신호면 5GHz부터 (11/25 실제 PC에서 2.4GHz를 골랐음)"""
    from assist.clock import FakeClock
    st = Store(tmp_path / "a.db")
    c = FakeClock(datetime(2026, 11, 25, 10))
    b1 = Brain(SimNet(c), AssistStore(st), c)
    assert b1.ap_name(A2) == "1번 공유기" and b1.ap_name(A1) == "2번 공유기"
    b2 = Brain(SimNet(c), AssistStore(Store(tmp_path / "a.db")), c)
    assert b2.ap_name(A1) == "2번 공유기" and b2.ap_name(B1) == "3번 공유기"
    vis = [{"bssid": A1, "quality": 86, "band": "2.4GHz", "connectable": True},
           {"bssid": A2, "quality": 85, "band": "5GHz", "connectable": True}]
    assert bandit.rank([], vis, "stable", c.now(), explore=False)[0]["bssid"] == A2


def test_import_skips_two_collectors_at_once(tmp_path):
    """수집 둘이 동시에 돌아 줄이 섞인 구간은 빼고, 다음 사이클(틱이 1로 돌아감)은 새 시행으로 (11/24 07:13 실제 기록)"""
    import csv
    from assist import collect as m
    f = tmp_path / "log.csv"
    def row(trial, b, tick, t="07:13"):
        return ["2026-11-24", t, "R", trial, b, "80", "", "100", "36", "5GHz", "", "", tick, "1", "성공", "Windows",
                "", "", ""]
    rows = [row("1", "aa", "1"), row("4", "bb", "1"), row("1", "aa", "2"), row("4", "bb", "2"),   # 섞임
            row("1", "cc", "1", "07:20"), row("1", "cc", "2", "07:20"),                          # 사이클 1
            row("1", "cc", "1", "07:30"), row("1", "cc", "2", "07:30")]                          # 사이클 2
    with f.open("w", newline="", encoding="utf-8-sig") as fh:
        csv.writer(fh).writerows([m.HEAD] + rows)
    ts = m.trials(f)
    assert [(t["bssid"], len(t["rows"]), t["overlap"]) for t in ts] == [
        ("aa", 2, True), ("bb", 2, True), ("cc", 2, False), ("cc", 2, False)]
    r = m.import_csv(f, tmp_path / "n.db", log=lambda *_: None)
    assert r["added"] == 2 and r["mixed"] == 2


def test_faster_switch_fresh_scan_and_monitor_pause():
    """연결 줄이기 (11/25): 방금 스캔했으면 P24가 다시 스캔하지 않게 Fresh=1 (게이트웨이가 받는 인자),
    넷닥이 옮기는 동안 실시간 모니터는 재지 않고 '옮기는 중'"""
    import threading
    from assist.net import LiveNet
    from gateway.write import WRITE_CATALOG
    sent = []

    class GW:
        audit = []
        def run(self, name, **k):
            sent.append((name, k))
            import types
            return types.SimpleNamespace(data={"ok": True, "data": {"bssid": "aa:bb:cc:dd:ee:ff"}})
    net = LiveNet(gateway=GW())
    net._ctx = {}
    net.connect("aa:bb:cc:dd:ee:ff", "ANYANG_UNIV", fresh=True)
    net.connect("aa:bb:cc:dd:ee:ff", "ANYANG_UNIV")
    assert sent[0][1].get("Fresh") == 1 and "Fresh" not in sent[1][1]
    assert "Fresh" in WRITE_CATALOG["rx_P24"].params
    a, net2, c = make_asst(None, here="아리관306호")
    held = threading.Event()
    done = threading.Event()
    def hold():
        with a.brain.lock:
            held.set()
            done.wait(5)
    threading.Thread(target=hold, daemon=True).start()
    held.wait(5)
    assert a.live_sample() is None and a._live_moving
    done.set()
    import time
    time.sleep(0.1)
    assert a.live_sample() is not None and not a._live_moving


def test_class_word_blocks_only_without_length():
    """'수업'이 들어가도 길이를 분명히 말했으면 막지 않음 (12/2 실사용: '지금부터 수업인데 1시간동안 절대 안 끊기게 해줘'를 '못 함'으로 막음).
    수업 시각 기준('수업 끝나기 5분 전'), 교시, 시간표는 계속 '못 함'"""
    r = quick_parse("지금부터 수업인데 1시간동안 절대 안 끊기게 해줘", ROOMS, "아리관306호")
    assert r["action"] == "plan" and r["plan"]["until"]["minutes"] == 60 and r["plan"]["strict"]
    for t in ("자료구조 수업 끝나기 5분 전에 와이파이 다시 맞춰 줘", "수업 끝나면 연결 풀어줘", "3교시 동안 안 끊기게", "시간표 넣을게 1시간 동안"):
        assert quick_parse(t, ROOMS, "아리관306호")["action"] == "cannot", t


def test_gemini_answer_not_overwritten_by_rules():
    """규칙이 AI 답을 통째로 바꾸는 건 로컬 AI일 때만 (12/2). Gemini가 '수업인데 30분 동안'을 계획으로 알아들으면 그대로,
    같은 답이 로컬 AI에서 왔으면 규칙('시간표는 안 씀' → 못 함)이 덮어씀"""
    from assist import agent as am
    plan = {"reply": "30분 동안 연결을 유지할게요", "action": "plan",
            "plan": {"when": {"type": "now"}, "steps": [{"do": "connect_best"}, {"do": "guard"}],
                     "until": {"type": "minutes", "minutes": 30}}}
    text = "수업 시작하면 끝날 때까지 지켜 줘"          # 규칙은 수업 시각 기준이라 '못 함'
    assert quick_parse(text, ROOMS, "아리관306호")["action"] == "cannot"
    orig = am.external_ready
    am.external_ready = lambda llm: True
    try:
        out = am.Agent(AgentLLM(plan)).respond(text, "", rooms=ROOMS, here="아리관306호", online=True)
        assert out["action"] == "plan" and out["source"] == "gemini"

        class Local(AgentLLM):
            def chat_custom(self, system, content, schema):
                return super().chat_custom(system, content, schema) | {"source": "local"}
        out = am.Agent(Local(plan)).respond(text, "", rooms=ROOMS, here="아리관306호", online=None)
        assert out["action"] == "cannot" and "규칙 cannot" in out["checked"][0]
    finally:
        am.external_ready = orig


def test_words_fill_slots_ai_left_out():
    """말 단서 검사가 AI가 빠뜨린 칸만 채움 (12/2): '줌 끄면 원래대로'인데 끝 조건 없음 → 줌 꺼질 때까지, '절대'인데 strict 없음 → strict"""
    from assist.agent import check_against_words
    o = {"action": "plan", "plan": {"when": {"type": "app_start", "app": "zoom", "repeat": True},
                                    "steps": [{"do": "connect_best"}, {"do": "pin"}]}}
    r = check_against_words(o, "줌 수업 들어가면 고정해 두고 줌 끄면 원래대로 해 줘", ROOMS, "아리관306호")
    assert r["plan"]["until"] == {"type": "app_exit", "app": "zoom"}
    o = {"action": "plan", "plan": {"when": {"type": "now"}, "steps": [{"do": "connect_best"}, {"do": "guard"}],
                                    "until": {"type": "minutes", "minutes": 60}}}
    assert check_against_words(o, "1시간동안 절대 안끊기게 해줘", ROOMS, "아리관306호")["plan"]["strict"] is True
    o2 = {"action": "plan", "plan": {"when": {"type": "now"}, "steps": [{"do": "connect_best"}, {"do": "guard"}],
                                     "until": {"type": "minutes", "minutes": 60}}}
    assert not check_against_words(o2, "1시간 동안 안 끊기게 해줘", ROOMS, "아리관306호")["plan"].get("strict")


def test_local_ai_gets_short_reply_schema():
    """노트북 안 AI(로컬)에만 짧은 reply 지시와 글자 수 상한 (12/2: CPU에서 답 쓰기가 시간의 95%, 긴 문장 때문에 30초 초과)"""
    from assist import agent as am

    class Hybrid(AgentLLM):
        _try_external = True

        def chat_custom(self, system, content, schema, **kw):
            self.seen = (system, schema)
            return super().chat_custom(system, content, schema) | {"source": "local"}
    h = Hybrid({"reply": "네", "action": "answer"})
    orig = am.local_ready
    am.local_ready = lambda llm: True
    try:
        am.Agent(h).respond("핑 튀면 화남", "", rooms=ROOMS, here="아리관306호", online=False)
    finally:
        am.local_ready = orig
    assert h.seen[0].endswith(am.LOCAL_SHORT) and h.seen[1]["properties"]["reply"]["maxLength"] == 90
    assert "maxLength" not in am.AGENT_SCHEMA["properties"]["reply"]          # Gemini 틀은 그대로


def test_local_ai_actions_always_confirmed(monkeypatch):
    """로컬 AI가 낸 계획·취소는 무엇이든 실행 전에 확인 (12/2: 작은 모델이 질문·잡담을 계획·취소로 읽음).
    Gemini가 낸 같은 계획은 지금처럼 바로 실행"""
    import types
    a, net, c = make_asst(None, here="아리관306호")
    a.db.add_room("아리관306호", c.now())
    plan = {"room": "아리관306호", "goal": "stable", "when": {"type": "now"}, "steps": [{"do": "connect_best"}]}

    def answer(src, action="plan", **kw):
        monkeypatch.setattr(a.agent, "respond", lambda text, **k: {"action": action, "plan": dict(plan), "reply": "",
                                                                    "source": src, **kw})
    answer("local")
    out = a.chat("으ㅏㅇ앙")
    assert out[-1]["data"].get("confirm") and not a.runner.active()          # 바로 연결하지 않고 '이렇게 할까요?'
    a.confirms.clear()
    answer("gemini")
    out = a.chat("지금 연결해 줘")
    assert not out[-1]["data"].get("confirm") and out[-1]["data"].get("kind") == "start"
    a.runner.join()
    # 기다리는 작업 하나가 있을 때 로컬 AI가 '취소'를 냄 (가짜 시계라 진짜 작업은 바로 끝나서 작업 목록을 바꿔 끼움)
    task = types.SimpleNamespace(id="t1", status="waiting", plan={"title": "30분 뒤 연결"}, view=lambda: {"id": "t1", "status": "waiting"})
    cancelled = []
    monkeypatch.setattr(a.runner, "active", lambda: [task])
    monkeypatch.setattr(a.runner, "cancel", lambda tid: cancelled.append(tid) or True)
    answer("local", action="cancel", cancel_id="t1")
    out = a.chat("프롬프트 다 삭제해")
    assert out[-1]["data"].get("ask") and "30분 뒤 연결" in out[-1]["text"] and not cancelled   # 취소하지 않고 되물음
    out = a.chat("아니요")
    assert not cancelled and "그대로" in out[-1]["text"]
    answer("local", action="cancel", cancel_id="t1")
    a.chat("프롬프트 다 삭제해")
    a.chat("취소해")
    assert cancelled == ["t1"]                                                 # 학생이 고르면 취소
