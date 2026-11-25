"""생성형 AI 에이전트: 학생의 말 → 기록으로 답하기 또는 작업 계획 (assist/plan.py 부품 조립).

정해진 모드가 없으므로 부탁마다 AI가 부품을 고른다. AI가 하는 일:
  - 자유로운 말을 언제·무엇을·얼마 동안·기준으로 쪼개 계획으로 ("5분 뒤", "줌 켜지면", "다운로드 끝날 때까지"…)
  - 기록(측정·사건·학습 점수)을 엮어 질문에 답 ("아까 왜 끊겼어?")
  - 못 하는 일은 못 한다고, 애매하면 한 가지만 묻기
AI가 하지 않는 일: 숫자 비교로 공유기 고르기(밴딧), 명령 실행(실행기와 도구 게이트웨이).

AI가 쓸 수 없으면(인터넷 없음 + 로컬 AI 없음) 규칙으로 흔한 말만 읽는다 (quick_parse). 로컬 AI는 CPU에서 느려서
규칙으로 바로 읽히는 말은 규칙으로 먼저 처리한다.
"""
from __future__ import annotations

import json
import re
import time

from . import plan as planlib

ACTIONS = ("answer", "plan", "cancel", "timetable", "cannot", "ask")

AGENT_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "action": {"type": "string", "enum": list(ACTIONS)},
        "plan": planlib.PLAN_SCHEMA,
        "cancel_id": {"type": "string"},
        "quick": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["reply", "action"],
}

AGENT_SYSTEM = """너는 '넷닥', 대학생 노트북의 와이파이 비서다. 학생의 말을 듣고 (1) 기록으로 답하거나 (2) 작업 계획을 만든다.
넷닥에는 정해진 모드가 없다. 아래 부품을 조립해 처음 듣는 부탁도 계획으로 만든다.

[언제 when.type]
- now: 바로
- after: minutes분 뒤
- at: time "HH:MM"에
- class: 시간표의 수업 기준. subject(없으면 다음 수업), edge start/end, offset_min(수업 전이면 음수, 뒤면 양수)
- room_visible: room 강의실 공유기가 보이면 (그 강의실 기록이 있을 때만)
- app_start: app(zoom/teams/discord/webex/obs/game)이 켜지면
- quality_bad: 연결이 나빠지면
- repeat: true면 조건이 올 때마다 다시
[무엇을 steps.do] (순서대로, 최대 6개)
- connect_best: 그 강의실 기록(학습)으로 가장 알맞은 공유기에 연결
- connect: bssid 공유기에 연결 (학생이 공유기를 콕 집었을 때만. bssid 칸에는 [공유기 이름]의 이름을 그대로, 예: "3번 공유기")
- pin: 지금 공유기에 고정 / release: 고정 풀기
- measure: 연결 품질 재기 (speed=true면 속도도)
- notify: text 알리기 (연결은 안 바꿈)
- guard: until 동안 계속 재며 지키기. 정말 나쁠 때만 다른 공유기로 옮김
- repair: 인터넷이 안 될 때 노트북 쪽 고장 고치기 / speedup: 느릴 때 속도 개선
- report: 결과 알려 주기
[얼마 동안 until] (guard가 있을 때) minutes / app_exit(app) / download_done / class_end / manual
[기준 goal] stable(끊김·지연, 기본) / fast(속도) / low_latency(지연, 게임)
strict: "절대", "꼭", "중요한" 같은 말이면 true
max_moves: 지키는 동안 옮기는 최대 횟수 (기본 3, 0이면 안 옮김)

규칙
- 숫자(속도, 지연, 손실, 횟수, 점수, 시각)는 [기록]과 학생 말에 있는 것만 쓴다. 없으면 모른다고 한다.
- 강의실 room은 [강의실] 이름을 그대로. 학생이 새 강의실 이름을 말하면 그 이름. 말하지 않으면 [방금 넷닥이 물어본 것]의 강의실, 그다음 [지금 강의실], 그것도 없으면 비움.
- 질문이면 action="answer". 계획이면 action="plan"과 plan, reply는 무엇을 할지 한 문장.
- 학생이 시간표를 붙여 넣으면 action="timetable" (내용은 넷닥이 따로 읽음).
- 작업 취소면 action="cancel", cancel_id는 [진행 중인 작업]의 id.
- 넷닥 부품으로 안 되는 일(학교 공유기·회선 고치기, 다른 사람 끊기, 와이파이 비밀번호 알아내기 등)은 action="cannot": 이유와 대신 할 수 있는 것.
- "절대 안 끊기게"는 학교 회선 장애까지는 막지 못한다고 reply에 짧게 말한다.
- 무엇을 원하는지 정말 모르겠을 때만 action="ask": 한 가지만 묻고 quick에 고를 답 2~3개.
- reply는 2문장 이내, 존댓말(~요). 공유기는 '3번 공유기'처럼 이름으로 부르고 주소(MAC)는 말하지 않는다.

예시 (부탁은 이것 말고도 끝이 없다)
"5분 뒤 강의실 도착하니까 세팅해 줘" → when after minutes 5, steps [connect_best]
"1시간 동안 절대 안 끊기게" → when now, steps [connect_best, guard], until minutes 60, strict true
"줌 켜지면 알아서 안정적으로" → when app_start zoom repeat true, steps [connect_best, guard], until app_exit zoom
"306호 가면 알려만 줘, 바꾸진 말고" → when room_visible room 아리관306호, steps [notify text "306호 공유기가 보여요"]
"""

ADVISE_SCHEMA = {"type": "object", "properties": {"move": {"type": "boolean"}, "why": {"type": "string"}},
                 "required": ["move", "why"]}
ADVISE_SYSTEM = """너는 넷닥 와이파이 비서다. 학생이 부탁한 대로 연결을 지키는 중인데 지금 연결이 나쁘다.
다른 공유기로 옮길지 정한다. 옮기는 순간 1~3초 끊긴다. 후보의 기록 점수(mean, 0~1)가 지금보다 확실히 낫거나
지금이 끊김이면 옮긴다. 후보 기록이 거의 없거나 비슷하면, 잠깐 나쁜 것일 수 있으니 기다리는 편이 낫다.
why는 학생에게 보여 줄 한 문장(존댓말). 숫자는 주어진 것만."""

TIMETABLE_SYSTEM = """학생이 붙여 넣은 시간표를 읽어 수업마다 한 줄로 만든다.
day는 월화수목금토일 중 하나, start/end는 24시간 "HH:MM", subject는 과목 이름, room은 강의실(없으면 빈 문자열).
교시만 있으면 1교시=09:00 시작, 1시간 간격, 수업 50분으로 계산한다. 한 과목이 여러 요일이면 요일마다 한 줄.
읽을 수 없는 줄은 빼고 note에 짧게 적는다."""


# ---------------------------------------------------------------- 지어낸 숫자 찾기
_NUM = re.compile(r"(\d+(?:\.\d+)?)\s*(mbps|ms|%|점|번|회)", re.I)


def _norm_num(s: str) -> str:
    f = float(s)
    return str(int(f)) if f == int(f) else f"{f:g}"


def invented_numbers(reply: str, *sources: str) -> list[str]:
    """답에 나온 '숫자+단위' 중 기록·학생 말에 없는 것 (검증: 지어낸 숫자 0건)"""
    have = {_norm_num(m.group(0)) for m in re.finditer(r"\d+(?:\.\d+)?", " ".join(sources))}
    return [m.group(0) for m in _NUM.finditer(reply or "") if _norm_num(m.group(1)) not in have]


# ---------------------------------------------------------------- 규칙으로 읽기 (AI가 없을 때)
_KO_NUM = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "열": 10, "반": 0.5}


def _num(s: str) -> float | None:
    s = s.strip()
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    return _KO_NUM.get(s)


def quick_parse(text: str, rooms: list[str], here: str | None = None, pending: dict | None = None,
                tasks: list[dict] | None = None) -> dict | None:
    """흔한 말만 규칙으로. 읽지 못하면 None. pending: 넷닥이 방금 물어본 것 (수업 전 '가고 계세요?')"""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s:
        return None
    low = s.lower()
    room = next((r for r in sorted(rooms, key=len, reverse=True) if r and (r in s or r.replace("호", "") in s)), None)
    if not room:
        m = re.search(r"(\d{3,4})\s*호", s)
        if m:
            room = next((r for r in rooms if m.group(1) in r), None)
    if pending and pending.get("room") and not room:
        room = pending["room"]
    room = room or here

    if re.search(r"(취소|그만해|멈춰|중지)", s):
        act = [t for t in (tasks or []) if t.get("status") in ("waiting", "running")]
        if act:
            return {"action": "cancel", "cancel_id": act[0]["id"], "reply": "진행 중인 작업을 취소할게요."}
        return {"action": "answer", "reply": "지금 진행 중인 작업이 없어요."}
    if re.search(r"(안 ?가|안 갈|결석|휴강)", s) and pending:
        return {"action": "answer", "reply": "알겠어요. 오늘은 그대로 둘게요."}
    if re.search(r"고정.*(풀|해제)|풀어", s):
        return _plan({"when": {"type": "now"}, "steps": [{"do": "release"}]}, "고정을 풀게요.")
    # 고장: 고치기 탭 대신 말로 (11/25). 원인은 규칙 검사 C01~C10이 찾고 처방이 고친다
    if re.search(r"(인터넷|와이파이|wifi|네트워크|사이트|웹).{0,8}(안 ?돼|안 ?됨|안 ?되|먹통|안 ?열|안 ?들어가|끊겼|고장)"
                 r"|고쳐", low) and not re.search(r"(동안|분 뒤|시간 뒤|켜지면|지켜)", s):
        return _plan({"when": {"type": "now"}, "steps": [{"do": "repair"}]},
                     "노트북 쪽 고장인지 검사하고, 원인을 찾으면 고칠게요.")
    if re.search(r"느려|느리|버벅|렉", s) and not room:
        return _plan({"when": {"type": "now"}, "steps": [{"do": "speedup"}]},
                     "왜 느린지 재 보고 빨라지는 쪽으로 바꿔 볼게요.")

    goal = "fast" if re.search(r"(빠르|빨리|속도|다운로드|다운|업로드)", s) else (
        "low_latency" if re.search(r"(게임|핑|지연)", s) else "stable")
    strict = bool(re.search(r"(절대|꼭|무조건|중요)", s))
    when = {"type": "now"}
    m = re.search(r"([\d.]+|한|두|세|네|다섯|열|반)\s*(시간|분)\s*(?:뒤|후|있다가|지나서)", s)
    if m and _num(m.group(1)) is not None:
        when = {"type": "after", "minutes": int(_num(m.group(1)) * (60 if m.group(2) == "시간" else 1))}
    m2 = re.search(r"(오전|오후)?\s*(\d{1,2})\s*시\s*(?:(\d{1,2})\s*분|반)?\s*(?:에|부터)", s)
    if m2 and when["type"] == "now":
        h = int(m2.group(2)) % 24
        if m2.group(1) == "오후" and h < 12:
            h += 12
        mi = int(m2.group(3) or (30 if "반" in m2.group(0) else 0))
        when = {"type": "at", "time": f"{h:02d}:{mi:02d}"}
    app = next((k for k, ws in {"zoom": ("줌", "zoom"), "teams": ("팀즈", "teams"), "discord": ("디스코드", "discord"),
                                "webex": ("웹엑스", "webex"), "game": ("게임",)}.items()
                if any(w in low for w in ws)), None)
    if app and re.search(r"(켜지|켜면|시작하면|들어가면|열리면)", s):
        when = {"type": "app_start", "app": app, "repeat": bool(re.search(r"(마다|항상|매번|알아서)", s))}

    dur = None
    m3 = re.search(r"([\d.]+|한|두|세|네|다섯|반)\s*(시간|분)\s*(?:동안|내내|정도)?", s)
    if m3 and _num(m3.group(1)) is not None and (when.get("type") != "after" or m3.start() != m.start()):
        if re.search(r"(동안|내내|끊기|안정|지켜)", s):
            dur = int(_num(m3.group(1)) * (60 if m3.group(2) == "시간" else 1))
    guard = dur is not None or bool(re.search(r"(안 ?끊기|끊기지|지켜|계속|안정적)", s)) or when["type"] == "app_start"
    until = None
    if guard:
        if dur:
            until = {"type": "minutes", "minutes": dur}
        elif app and when.get("type") == "app_start":
            until = {"type": "app_exit", "app": app}
        elif re.search(r"다운로드.*(끝|다 받)", s):
            until = {"type": "download_done"}
        elif re.search(r"수업.*(끝|동안)", s):
            until = {"type": "class_end"}
        else:
            until = {"type": "minutes", "minutes": 60}
    elif re.search(r"다운로드.*(끝|다 받)", s):
        guard, until, goal = True, {"type": "download_done"}, "fast"

    connect = bool(re.search(r"(연결|세팅|맞춰|붙여|잡아|바꿔|도착|와이파이|공유기)", s)) or guard
    if pending and re.search(r"(도착|왔어|가고 있|가는 중|응|네|맞아)", s):
        connect = True
    if re.search(r"(재 ?줘|측정|어때|괜찮아)", s) and not guard:
        return _plan({"room": room, "goal": goal, "when": when, "steps": [{"do": "measure", "speed": goal == "fast"}]},
                     "지금 연결을 재 볼게요.")
    if not connect:
        return None
    steps = [{"do": "connect_best"}] + ([{"do": "guard"}] if guard else [])
    p = {"room": room, "goal": goal, "strict": strict, "when": when, "steps": steps}
    if until:
        p["until"] = until
    reply = None
    return _plan(p, reply)


def _plan(p: dict, reply: str | None) -> dict:
    return {"action": "plan", "plan": p, "reply": reply or "", "source": "rule"}


# ---------------------------------------------------------------- AI
def _parse(r: dict) -> dict:
    text = ((r or {}).get("message") or {}).get("content") or ""
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`").split("\n", 1)[-1]
    return json.loads(text)


def external_ready(llm) -> bool:
    """Gemini를 바로 쓸 수 있나 (쓸 수 없으면 로컬 AI라 느림)"""
    skip = getattr(llm, "_skip_reason", None)
    if skip is None:
        return True                 # 테스트용 가짜 AI 등: 바로 답함
    try:
        return skip() == ""
    except Exception:
        return False


def local_ready(llm) -> bool:
    try:
        a = (getattr(llm, "local", None) or llm).available()
        return bool(a.get("running") and a.get("model"))
    except Exception:
        return False


class Agent:
    def __init__(self, llm):
        self.llm = llm

    def respond(self, text: str, context: str, *, rooms: list[str], here: str | None = None,
                pending: dict | None = None, tasks: list[dict] | None = None, prefer_rule_when_slow: bool = True,
                history: str = "", aps: dict[str, str] | None = None) -> dict:
        """반환: {action, reply, plan?, cancel_id?, quick?, source(gemini/local/rule), ms, error?}
        aps: 공유기 이름 → 주소. AI에게는 이름만 보내고 (주소는 밖으로 안 나감), connect의 이름을 여기서 주소로 바꾼다"""
        t0 = time.perf_counter()
        fast_ai = external_ready(self.llm) if self.llm else False
        from . import timetable
        if len(timetable.parse_rule(text)) >= 1 and len(text.splitlines()) >= 1 and not fast_ai:
            return {"action": "timetable", "reply": "", "source": "rule", "ms": 0}
        if not fast_ai and prefer_rule_when_slow:
            r = quick_parse(text, rooms, here, pending, tasks)
            if r:
                return r | {"ms": int((time.perf_counter() - t0) * 1000)}
            if not self.llm or not local_ready(self.llm):
                return {"action": "cannot", "source": "rule",
                        "reply": "지금은 AI를 쓸 수 없어서 흔한 부탁만 알아들어요. 아래 버튼이나 강의실 버튼을 써 주세요.",
                        "quick": ["지금 연결해 줘", "1시간 동안 안 끊기게", "고정 풀어 줘"],
                        "ms": int((time.perf_counter() - t0) * 1000)}
        content = f"{context}\n\n[최근 대화]\n{history or '(없음)'}\n\n[학생]\n{text}"
        from ai import usage
        err = ""
        for attempt in range(2):
            try:
                with usage.purpose("chat"):
                    r = self.llm.chat_custom(AGENT_SYSTEM, content, AGENT_SCHEMA)
                out = _parse(r)
                if out.get("action") not in ACTIONS:
                    raise ValueError(f"모르는 action {out.get('action')!r}")
                if out["action"] == "plan":
                    for s in (out.get("plan") or {}).get("steps") or []:
                        if isinstance(s, dict) and s.get("do") == "connect" and str(s.get("bssid") or "").strip() in (aps or {}):
                            s["bssid"] = aps[str(s["bssid"]).strip()]
                    out["plan"] = planlib.validate(out.get("plan") or {}, rooms)
                out["quick"] = [str(q)[:20] for q in (out.get("quick") or [])][:3]
                out["reply"] = str(out.get("reply") or "")[:300]
                out["source"] = (r or {}).get("source") or "ai"
                out["model"] = (r or {}).get("model") or getattr(self.llm, "model", "")
                out["ms"] = int((time.perf_counter() - t0) * 1000)
                out["invented"] = invented_numbers(out["reply"], context, text, history)
                return out
            except planlib.PlanError as e:      # 틀을 어긴 계획: 무엇이 틀렸는지 알려 주고 한 번 더
                err = str(e)
                content += f"\n\n[넷닥] 방금 계획이 틀에 맞지 않아요: {err}. 부품 목록 안에서 고쳐서 다시."
            except Exception as e:
                err = f"{type(e).__name__}: {e}"
                break
        if timetable.parse_rule(text):
            return {"action": "timetable", "reply": "", "source": "rule", "error": err, "ms": 0}
        r = quick_parse(text, rooms, here, pending, tasks)
        if r:
            return r | {"ms": int((time.perf_counter() - t0) * 1000), "error": err}
        return {"action": "cannot", "source": "rule", "error": err, "ms": int((time.perf_counter() - t0) * 1000),
                "reply": "잘 알아듣지 못했어요. 조금 다르게 말해 주시거나 아래 버튼을 써 주세요.",
                "quick": ["지금 연결해 줘", "1시간 동안 안 끊기게"]}

    def advise(self, situation: dict) -> dict | None:
        """지키는 중 옮길지. Gemini를 바로 쓸 수 있을 때만 (로컬은 느려서 그동안 규칙으로)"""
        if not self.llm or not external_ready(self.llm):
            return None
        from ai import usage
        with usage.purpose("advise"):
            r = self.llm.chat_custom(ADVISE_SYSTEM, json.dumps(situation, ensure_ascii=False, default=str),
                                     ADVISE_SCHEMA)
        d = _parse(r)
        return {"move": bool(d.get("move")), "why": str(d.get("why") or "")[:120]}

    def read_timetable(self, text: str) -> dict:
        """시간표 글 → 줄 목록. AI 먼저, 안 되면 규칙"""
        from . import timetable
        rule = timetable.parse_rule(text)
        if not self.llm or not (external_ready(self.llm) or local_ready(self.llm)):
            return {"entries": rule, "source": "rule", "note": "" if rule else "읽을 수 있는 줄이 없어요"}
        try:
            from ai import usage
            with usage.purpose("timetable"):
                r = self.llm.chat_custom(TIMETABLE_SYSTEM, text[:4000], timetable.TIMETABLE_SCHEMA)
            d = _parse(r)
            rows = timetable.clean(d.get("entries") or [])
            if rows or not rule:
                return {"entries": rows, "source": (r or {}).get("source") or "ai", "note": str(d.get("note") or "")[:200]}
        except Exception as e:
            return {"entries": rule, "source": "rule", "note": f"AI가 읽지 못해 규칙으로 읽었어요 ({type(e).__name__})"}
        return {"entries": rule, "source": "rule", "note": ""}
