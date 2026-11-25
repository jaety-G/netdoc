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
    assert "끊김" in out[-1]["text"] and "1번 공유기" in out[-1]["text"] and ":" not in out[-1]["text"].split("끊김")[1][:12]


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
    assert "번 공유기" in llm.calls[0][1] and A1 not in llm.calls[0][1]          # AI에게는 공유기 주소 대신 이름만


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
    """--fixed 순위 (11/24 정함): 속도(가장 빠른 것 대비 %) x 0.5 + 신호 평균 x 0.25 + 연결 유지 % x 0.25.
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
    assert [(x["bssid"], x["score"]) for x in r] == [("bb", 77.5), ("aa", 61.7), ("cc", 48.3)]
    # bb: 100x0.5 + 90x0.25 + 20x0.25 / aa: 33.3x0.5 + 80x0.25 + 100x0.25 / cc: 16.7x0.5 + 60x0.25 + 100x0.25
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
    monkeypatch.setattr(m, "speed_mbps", lambda: (50.0, 1000))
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

def test_collect_pc_column_and_header(tmp_path, monkeypatch):
    """팀원 수집 (11/24): --pc 이름이 PC 칸에, 속도 실패는 이유를 알림. 칸이 다른 옛 파일엔 이어 쓰지 않음"""
    import csv
    import types
    from assist import collect as m
    monkeypatch.setattr(m, "OUT", tmp_path / "log.csv")
    monkeypatch.setattr(m, "MEASURE_SEC", 1)
    monkeypatch.setattr(m, "TICK_SEC", 1)
    monkeypatch.setattr(m, "SETTLE_SEC", 0)
    monkeypatch.setattr(m, "speed_mbps", lambda: (None, 0))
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
    # 속도를 못 받는 가짜 와이파이라 '인터넷 안 됨' (11/25)
    assert rows and all(r["PC"] == "팀원1" and r["bssid"] == "aa" and r["연결"] == "인터넷 안 됨" for r in rows)
    assert any("속도 측정 실패" in x for x in logs)
    m.OUT.write_text("날짜,시각\n", encoding="utf-8-sig")
    assert m.main("R", net=Net(), log=logs.append) == 1 and "칸이 지금 형식과 다릅니다" in logs[-1]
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
    """수집 (11/25): 틱마다 지연·흔들림·손실, 붙었는데 속도를 못 받으면 '인터넷 안 됨'(2틱 연속이면 다음 공유기),
    목록 읽기가 한 번 실패해도 계속, 11/25 전 칸의 파일은 백업 뒤 빈칸 3개를 붙여 이어 씀"""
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
    calls = {"read": 0}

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
            return {"connected": True, "rtt_ms": 4.0, "jitter_ms": 1.5, "loss": 0.0, "sent": count}

        def connect(self, b, p):
            Net.cur = b
            monkeypatch.setattr(m, "speed_mbps", lambda: (speeds[b], 0 if speeds[b] is None else 10**6))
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
    # 지연 칸이 없는 11/25 전 기록: 안정 = 연결 유지 비율
    old = {"rows": [{"틱": "1", "연결": "성공", "속도(Mbps)": "100"}, {"틱": "2", "연결": "옮겨짐", "속도(Mbps)": ""}]}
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
