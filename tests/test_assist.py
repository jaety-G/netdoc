"""비서 (assist/): 품질, 밴딧, 계획 틀, 규칙 읽기, 실행기, 에이전트, 서비스."""
import json
import random
from datetime import datetime, timedelta

import pytest

from assist import bandit, plan as P, quality, timetable
from assist.agent import Agent, invented_numbers, quick_parse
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


def test_bandit_explores_unknown_ap_and_forgets_old_records():
    now = datetime(2026, 11, 17, 11, 0)
    vis = [{"bssid": A1, "quality": 80, "connectable": True}, {"bssid": A2, "quality": 80, "connectable": True}]
    obs = _obs(A1, 0.6, now - timedelta(days=1), 3)
    picks = [bandit.rank(obs, vis, "stable", now, random.Random(i))[0]["bssid"] for i in range(300)]
    assert 40 < picks.count(A2) < 260     # 모르는 공유기도 꽤 시험해 봄
    old = _obs(A2, 1.0, now - timedelta(days=60), 5)
    post = bandit.posterior(old, "stable", now)
    assert post[A2]["n"] < 0.3            # 두 달 전 기록은 거의 안 믿음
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
    assert P.describe(p) == "지금 아리관306호에서 가장 안정적인 공유기에 연결, 1시간 동안 절대 안 끊기게 지키기 (옮기기 최대 3번)"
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
    ("오늘 회의 있으니까 1시간 동안 절대 안 끊기게 해 줘", "지금 가장 안정적인 공유기에 연결, 1시간 동안 절대 안 끊기게 지키기 (옮기기 최대 3번)"),
    ("306호 연결해줘", "지금 아리관306호에서 가장 안정적인 공유기에 연결"),
    ("줌 켜지면 알아서 안정적으로 해줘", "줌이 켜지면 (그때마다) 가장 안정적인 공유기에 연결, 줌 끝날 때까지 지키기 (옮기기 최대 3번)"),
    ("이 다운로드 끝날 때까지 제일 빠른 걸로", "지금 가장 빠른 공유기에 연결, 다운로드가 끝날 때까지 지키기 (옮기기 최대 3번)"),
    ("오후 3시에 도서관3층 와이파이 맞춰줘", "15:00에 도서관3층에서 가장 안정적인 공유기에 연결"),
    ("30분 동안 게임할 건데 핑 안 튀게", "지금 가장 지연이 적은 공유기에 연결, 30분 동안 지키기 (옮기기 최대 3번)"),
    ("고정 풀어줘", "지금 고정 풀기"),
])
def test_quick_parse_common_requests(text, expect):
    r = quick_parse(text, ROOMS)
    assert r["action"] == "plan"
    assert P.describe(P.validate(r["plan"], ROOMS)) == expect


def test_quick_parse_uses_what_netdoc_just_asked():
    pend = {"room": "아리관306호"}
    r = quick_parse("5분 뒤 도착해", ROOMS, pending=pend)
    assert r["plan"]["room"] == "아리관306호" and r["plan"]["when"] == {"type": "after", "minutes": 5}
    assert quick_parse("오늘은 안 가", ROOMS, pending=pend)["action"] == "answer"
    assert quick_parse("아까 왜 끊겼어?", ROOMS) is None          # 질문은 AI 몫 (규칙은 기록 요약만)


def test_invented_numbers():
    ctx = "[최근 측정] 지연 중앙값 6ms, 끊김 2번"
    assert invented_numbers("지연은 6ms였고 끊김 2번이에요", ctx) == []
    assert invented_numbers("속도가 180Mbps라서 빨라요", ctx) == ["180Mbps"]


# ---------------------------------------------------------------- 시간표
def test_timetable_rule_parse_and_next_class():
    rows = timetable.parse_rule("월 09:00-10:15 리눅스 아리관306호\n화목 3-4교시 자료구조 아리관305\n금 2교시 채플")
    assert rows[0] == {"day": 0, "start": "09:00", "end": "10:15", "subject": "리눅스", "room": "아리관306호"}
    assert [r["day"] for r in rows] == [0, 1, 3, 4] and rows[1]["start"] == "11:00" and rows[1]["end"] == "12:50"
    at, row = timetable.next_class(rows, datetime(2026, 11, 17, 9, 0))      # 화요일
    assert at == datetime(2026, 11, 17, 11, 0) and row["subject"] == "자료구조"
    at, _ = timetable.next_class(rows, datetime(2026, 11, 17, 9, 0), "리눅스", "start", -10)
    assert at == datetime(2026, 11, 23, 8, 50)                               # 다음 주 월요일 10분 전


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
    assert t.status == "done" and "지켰어요" in t.summary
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
    a.chat("3분 뒤에 도서관 가서 과제 영상 올릴 건데 미리 빠른 걸로 해놔")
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
    assert t.status == "done" and "60분 동안 지켰어요" in t.summary


def test_timetable_paste_confirm_nudge_and_arrive():
    """시간표 → 저장 → 수업 10분쯤 전 먼저 묻기 → '도착했어' → 그 강의실에서 연결 (AI 없이도)"""
    a, net, c = make_asst(None, here="복도", start=datetime(2026, 11, 17, 10, 40))
    a.chat("화 11:00-12:15 자료구조 아리관305호\n월 09:00-10:15 리눅스 아리관306호")
    assert a.messages()[-1]["data"]["confirm"]
    a.chat("네")
    assert len(a.db.timetable()) == 2 and a.db.room_by_name("아리관305호")
    c.advance(10 * 60)            # 10:50 → 수업 10분 전
    a.tick()
    nudge = a.messages()[-1]
    assert nudge["data"]["kind"] == "nudge" and "자료구조" in nudge["text"] and "아리관305호" in nudge["text"]
    net.move("아리관305호")
    a.chat("도착했어")
    a.runner.join(5)
    assert net.cur in (B1, "70:5d:cc:30:05:02") and a._here_name() == "아리관305호"


def test_rule_answer_when_ai_is_off():
    a, net, c = make_asst(None, here="아리관306호")
    a.db.add_event(c.now(), "drop", None, A1, {})
    out = a.chat("아까 왜 끊겼어?")
    assert "끊김" in out[-1]["text"] and "…06:01" in out[-1]["text"]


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
    rid = a.add_room("아리관306호")["id"]
    net.connect(A1, "ANYANG_UNIV")
    net.degrade(A1, 0.6)
    p = P.resolve(P.validate({"room": "아리관306호", "when": {"type": "now"}, "steps": [{"do": "guard"}],
                              "until": {"type": "minutes", "minutes": 3}}, ROOMS), c.now())
    t = a.runner.submit(p, start=False)
    a.runner._run(t)
    assert t.stats["guard"]["moves"] == 0 and any("조금 더 지켜볼게요" in x["text"] for x in t.log)
    assert 1 <= len(llm.calls) <= 4 and llm.calls[0][0].startswith("너는 넷닥 와이파이 비서다")    # 1분에 한 번만 물음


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
    aps = cl.get(f"/api/assist/rooms/{room['id']}/aps").json()["aps"]
    assert aps and all(a["ssid"] == "ANYANG_UNIV" for a in aps)
    msgs = cl.post("/api/assist/chat", json={"text": "2시간 동안 안 끊기게 해줘"}, headers=H).json()["messages"]
    pid = msgs[-1]["data"]["confirm"]
    assert cl.post("/api/assist/confirm", json={"id": pid, "yes": False}, headers=H).json()["started"] is False
    assert cl.post("/api/assist/confirm", json={"id": pid, "yes": True}, headers=H).status_code == 404
    tt = cl.post("/api/assist/timetable", json={"text": "화 11:00-12:15 자료구조 아리관305호"}, headers=H).json()
    assert tt["entries"][0]["subject"] == "자료구조"
    cl.post("/api/assist/confirm", json={"id": tt["confirm"], "yes": True}, headers=H)
    assert cl.get("/api/assist/timetable").json()["entries"][0]["room"] == "아리관305호"
    st2 = cl.post("/api/assist/sim", json={"move": True, "here": "도서관3층"}, headers=H).json()
    assert st2["here"] == "도서관3층"
    after = msgs[-1]["id"]
    new = cl.get(f"/api/assist/messages?after={after}").json()["messages"]
    assert all(m["id"] > after for m in new)
