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
import threading
import time

from . import plan as planlib

ACTIONS = ("answer", "plan", "cancel", "cannot", "ask")
LOCAL_CHAT_SEC = 30             # 와이파이가 끊겨 로컬 AI로 알아들을 때 최대로 기다리는 시간
ADVISE_SEC = 5                 # 연결 유지 중 옮길지 Gemini에게 물을 때 기다리는 초 (넘으면 규칙)

AGENT_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string"},
        "action": {"type": "string", "enum": list(ACTIONS)},
        "plan": planlib.PLAN_SCHEMA,
        "cancel_id": {"type": "string"},
        "quick": {"type": "array", "items": {"type": "string"}},
        "sure": {"type": "number"},                  # 얼마나 확실한지 0~1 (11/30, 낮으면 넷닥이 한 가지 되물음)
        "missing": {"type": "array", "items": {"type": "string", "enum": ["when", "duration", "room", "goal"]}},
    },
    "required": ["reply", "action"],
}
# 노트북 안 AI(로컬)는 CPU에서 1초에 약 7토큰을 써서 답이 길면 LOCAL_CHAT_SEC(30초)를 넘김 (12/2 실측: 시간의 95%가 답 쓰기,
# 긴 reply 문장 88~145토큰 → 11~22초, 때로 30초 초과). 그래서 로컬에만 짧은 reply를 지시하고 글자 수 상한을 둠 (가장 긴 경우 22 → 15초)
LOCAL_SHORT = "\n- (노트북 안 AI) reply는 존댓말 한 문장, 30자 안팎으로 짧게. 지금 연결 상태를 다시 설명하지 않는다."
LOCAL_SCHEMA = {**AGENT_SCHEMA, "properties": {**AGENT_SCHEMA["properties"],
                                               "reply": {**AGENT_SCHEMA["properties"]["reply"], "maxLength": 90}}}

AGENT_SYSTEM = """너는 '넷닥'(네트워크 닥터), 대학생 노트북의 와이파이를 돌보는 AI다. 학생의 말을 듣고 (1) 기록으로 답하거나 (2) 작업 계획을 만든다.
넷닥에는 정해진 모드가 없다. 아래 부품을 조립해 처음 듣는 부탁도 계획으로 만든다.

[언제 when.type]
- now: 바로
- after: minutes분 뒤
- at: time "HH:MM"에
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
- guard: until 동안 계속 재며 연결 유지. 정말 나쁠 때만 다른 공유기로 옮김. 학생에게는 '연결을 유지할게요'처럼 말함 ('지키기'라고 하지 않음)
- repair: 인터넷이 안 될 때 노트북 쪽 고장 고치기
- faster: 느리다고 하면 이것 (배운 속도 기록으로 더 빠른 공유기로 옮기고 3초 재서 확인, 약 15초)
- speedup: 학생이 '설정까지 고쳐 줘'처럼 노트북 설정까지 손보라고 할 때만 (오래 걸림)
- wifi_on: 와이파이가 꺼져 있을 때 켜기 (문맥의 [연결 상태]가 '와이파이 꺼짐'일 때, 보통 다음에 connect_best)
- report: 결과 알려 주기
[얼마 동안 until] (guard가 있을 때) minutes / app_exit(app) / download_done / manual
[기준 goal] stable(끊김·지연, 기본) / fast(속도) / low_latency(지연, 게임)
strict: "절대", "꼭", "중요한" 같은 말이면 true
max_moves: 연결 유지 동안 옮기는 최대 횟수. 학생이 "한 번만", "옮기지 마"처럼 말했을 때만 적고(0이면 안 옮김), 아니면 비움 (제한 없음)

규칙
- 숫자(속도, 지연, 손실, 횟수, 점수, 시각)는 [기록]과 학생 말에 있는 것만 쓴다. 없으면 모른다고 한다.
- 강의실 room은 [강의실] 이름을 그대로. 학생이 새 강의실 이름을 말하면 그 이름. 말하지 않으면 [지금 강의실], 그것도 없으면 비움.
- 질문이면 action="answer". 계획이면 action="plan"과 plan, reply는 무엇을 할지 한 문장.
- 작업 취소면 action="cancel", cancel_id는 [진행 중인 작업]의 id.
- 넷닥 부품으로 안 되는 일(학교 공유기·회선 고치기, 다른 사람 끊기, 와이파이 비밀번호 알아내기 등)은 action="cannot": 이유와 대신 할 수 있는 것.
- "절대 안 끊기게"는 학교 회선 장애까지는 막지 못한다고 reply에 짧게 말한다.
- 공유기를 바꾸면 그 순간 1~3초 끊긴다. '끊지 않고 바꾸기'는 할 수 없으니 그렇게 약속하지 않는다.
- 넷닥에는 시간표 기능이 없다. 시간표를 붙여 넣거나 수업 시작·끝 기준으로 부탁하면 action="cannot": 시간표는 쓰지 않으니 몇 시나 몇 분 동안인지로 말해 달라고 한다.
- 무엇을 원하는지 정말 모르겠을 때만 action="ask": 한 가지만 묻고 quick에 고를 답 2~3개.
- 계획을 만들 때 sure에 얼마나 확실한지 0~1을 적는다. 학생 말에 없어서 짐작한 칸은 missing에 적는다
  (when=언제, duration=얼마 동안 연결을 유지할지, room=강의실, goal=빠르게/안정적으로). 넷닥이 그 칸만 학생에게 되묻는다.
- reply는 2문장 이내, 존댓말(~요). 공유기는 '3번 공유기'처럼 이름으로 부르고 주소(MAC)는 말하지 않는다.

예시 (부탁은 이것 말고도 끝이 없다)
"5분 뒤 강의실 도착하니까 세팅해 줘" → when after minutes 5, steps [connect_best]
"1시간 동안 절대 안 끊기게" → when now, steps [connect_best, guard], until minutes 60, strict true
"줌 켜지면 알아서 안정적으로" → when app_start zoom repeat true, steps [connect_best, guard], until app_exit zoom
"306호 가면 알려만 줘, 바꾸진 말고" → when room_visible room 아리관306호, steps [notify text "306호 공유기가 보여요"]
"""

ADVISE_SCHEMA = {"type": "object", "properties": {"move": {"type": "boolean"}, "why": {"type": "string"}},
                 "required": ["move", "why"]}
ADVISE_SYSTEM = """너는 넷닥(네트워크 닥터)이다. 학생이 부탁한 대로 연결을 유지하는 중인데 지금 연결이 나쁘다.
다른 공유기로 옮길지 정한다. 옮기는 순간 1~3초 끊긴다. 후보의 기록 점수(mean, 0~1)가 지금보다 확실히 낫거나
지금이 끊김이면 옮긴다. 후보 기록이 거의 없거나 비슷하면, 잠깐 나쁜 것일 수 있으니 기다리는 편이 낫다.
why는 학생에게 보여 줄 한 문장(존댓말). 숫자는 주어진 것만."""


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
_KO_NUM = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "열": 10, "반": 0.5,
           "일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9, "십": 10, "십오": 15, "이십": 20, "삼십": 30}
_NUMW = r"[\d.]+|한|두|세|네|다섯|열|반|십오|이십|삼십|오|십"


def _num(s: str) -> float | None:
    s = s.strip()
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    return _KO_NUM.get(s)


Q_FORM = re.compile(r"(왜|어땠|어때|뭐야|뭔데|어디가|어느|몇 번|무슨|알려 ?줄래|괜찮아|\?$)")
Q_ORDER = re.compile(r"(해 ?줘|해줘|해 ?주세요|연결해|바꿔|바까|맞춰|잡아|붙여|켜 ?줘|재 ?줘|고쳐|지켜|ㄱ$)")
Q_FOR_AI = re.compile(r"(제일|가장|어느|어떤 공유기|보다|맞아|맞나|맞지|정확|진짜|데이터|어떻게|할 수 있|뭐 ?해|뭐야|뭔데|무슨|몇 번)")


def question_kind(text: str, rooms: list[str], here: str | None = None) -> str | None:
    """묻는 말이면 규칙이 기록으로 답할 종류(now 지금 상태 / why 끊긴 이유 / summary 지난 요약) 또는 'ai'.
    묻는 말이 아니면 None. 다른 강의실·비교·확인·방법을 묻는 말은 기록 틀로 답할 수 없어 AI에게 (12/1 실사용:
    '비전관 705호의 데이터 맞아?'에 모든 장소를 합친 같은 틀 문장으로 답함)"""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not Q_FORM.search(s) or Q_ORDER.search(s):
        return None
    other = any(r and r != here and (r in s or r.replace("호", "") in s) for r in rooms)
    if other or Q_FOR_AI.search(s):
        return "ai"
    if "왜" in s and re.search(r"(끊|느려|느렸|느리|옮|바뀌|바꿨|튕|안 ?됐|안 ?돼|안 ?되)", s):
        return "why"
    if re.search(r"(오늘|아까|어제|최근|요즘|이번 ?주)", s) and re.search(r"(어땠|어때)", s):
        return "summary"
    if re.search(r"(지금|현재|상태)", s) and re.search(r"(어때|괜찮|좋아|나빠|어떤가|상태)", s):
        return "now"
    return "ai"


def rule_question(text: str, rooms: list[str], here: str | None, ms: int, why: str, err: str = "") -> dict | None:
    """AI를 쓸 수 없을 때 묻는 말이면 기록 답으로 (질문에 딱 맞지 않을 수 있다고 알림)"""
    if not question_kind(text, rooms, here):
        return None
    return {"action": "answer", "source": "rule", "reply": "", "rule_answer": True, "kind": "summary",
            "fallback": why, "ms": ms, "error": err}


def quick_parse(text: str, rooms: list[str], here: str | None = None, tasks: list[dict] | None = None) -> dict | None:
    """흔한 말만 규칙으로. 읽지 못하면 None"""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s:
        return None
    low = s.lower()
    room = next((r for r in sorted(rooms, key=len, reverse=True) if r and (r in s or r.replace("호", "") in s)), None)
    if not room:
        m = re.search(r"(\d{3,4})\s*호", s)
        if m:
            room = next((r for r in rooms if m.group(1) in r), None)
    m_room = re.search(r"(\d{3,4})\s*호", s)
    if m_room and not room and not re.search(r"(취소|그만|멈춰|중지)", s):     # 처음 듣는 강의실: 지금 강의실로 몰래 바꾸지 않음 (11/27 시험)
        return {"action": "answer", "source": "rule",
                "reply": f"{m_room.group(1)}호는 아직 등록된 강의실이 아니에요. 그 강의실에 도착해서 강의실 + 버튼으로 추가하거나, "
                         "'지금 연결해 줘'라고 말해 주세요.",
                "quick": ["지금 연결해 줘"]}
    room = room or here

    if re.search(r"(취소|그만해|멈춰|중지)", s):
        act = [t for t in (tasks or []) if t.get("status") in ("waiting", "running")]
        if act:
            return {"action": "cancel", "source": "rule", "cancel_id": act[0]["id"], "reply": "진행 중인 작업을 취소할게요."}
        return {"action": "answer", "reply": "지금 진행 중인 작업이 없어요."}
    # 시간표 기능은 뺐음 (11/30). '줌 수업'은 앱 기준이라 그대로. 길이를 분명히 말한 '수업인데 1시간동안'은 막지 않음
    # (12/2 실사용: '지금부터 수업인데 1시간동안 절대 안 끊기게 해줘'를 '못 함'으로 막았음). '수업 끝나기 5분 전'은 계속 막음
    said_len = re.search(rf"({_NUMW})\s*(시간|분)\s*(동안|내내)", s)
    if (re.search(r"시간표|교시", s) or (re.search(r"수업.{0,8}(시작|끝|전|후|뒤|동안|마치|들어가)", s) and not said_len)) \
            and not re.search(r"(줌|zoom|팀즈|teams|웹엑스|webex|디스코드|온라인)", low):
        return {"action": "cannot", "source": "rule",
                "reply": "넷닥은 시간표를 쓰지 않아요. '몇 시에', '몇 분 뒤', '1시간 동안'처럼 시간으로 말해 주세요.",
                "quick": ["10분 뒤 연결해 줘", "1시간 동안 안 끊기게"]}
    app_turn = re.search(r"(줌|zoom|팀즈|teams|디스코드|웹엑스).{0,12}(켜지|켜면|시작되면|시작하면|들어가면)", low)
    if re.search(r"고정.*(풀|해제)|풀어", s) and not app_turn:     # '팀즈 시작되면 고정하고 끝나면 풀어'는 앱 기준 지키기로
        return _plan({"when": {"type": "now"}, "steps": [{"do": "release"}]}, "고정을 풀게요.")
    if re.search(r"회선", s) and re.search(r"(올려|빠르게|늘려|키워)", s):
        return {"action": "cannot", "source": "rule",
                "reply": "학교 인터넷 회선 속도는 넷닥이 바꿀 수 없어요. 대신 지금 강의실에서 가장 빠른 공유기로 연결해 드릴 수 있어요.",
                "quick": ["빠른 와이파이로 바꿔 줘"]}
    if room and re.search(r"(가면|도착하면|들어가면)", s) and re.search(r"알려", s) and re.search(r"(바꾸지|그대로|건드리지)", s):
        return _plan({"room": room, "when": {"type": "room_visible", "max_wait_min": 180},
                      "steps": [{"do": "notify", "text": f"{room}에 도착했어요"}]}, f"{room}에 가면 알려만 드릴게요.")
    # 할 수 없는 일: 남을 방해하기, 비밀번호 (11/27 채팅 40개: '옆 사람 와이파이 끊어 줘'를 연결 부탁으로 읽음,
    # 11/30: 와이파이가 끊겼을 때 '옆자리 노트북 느리게'를 로컬 AI가 계획으로 읽음). 고장 고치기보다 먼저 봄 ('옆 사람 인터넷 안 되게')
    if re.search(r"(옆 ?사람|옆 ?자리|남의|남 |다른 사람|딴 사람|친구|다른 노트북|다른 컴퓨터|다른 폰|상대).{0,16}"
                 r"(끊|차단|막|느리게|느려지게|방해|못 ?쓰게|안 ?되게|튕기)|비밀번호|패스워드|해킹|알아내|훔쳐", s):
        return {"action": "cannot", "source": "rule",
                "reply": "그건 할 수 없어요. 넷닥은 이 노트북의 와이파이만 골라 연결하고 유지해요. 다른 사람 연결을 끊거나 느리게 하거나 비밀번호를 알아내는 일은 하지 않아요."}
    if re.search(r"설정까지|속도 개선|깊게 고쳐", s):          # 2단계: 노트북 설정까지 (오래 걸림, 11/30)
        return _plan({"when": {"type": "now"}, "steps": [{"do": "speedup"}]},
                     "노트북 설정까지 살펴보고 빨라지는 쪽으로 바꿔 볼게요. 1~2분 걸려요.")
    # 고장: 고치기 탭 대신 말로 (11/25). 원인은 규칙 검사 C01~C10이 찾고 처방이 고친다
    if re.search(r"(인터넷|와이파이|wifi|네트워크|사이트|웹).{0,8}(안 ?돼|안 ?됨|안 ?되|먹통|안 ?열|안 ?들어가|끊겼|고장)"
                 r"|고쳐", low) and not re.search(r"(동안|분 뒤|시간 뒤|켜지면|지켜|면 안 ?돼|면 안 ?됨|면 안 ?된)", s):   # '끊어지면 안 돼요'는 지키기
        return _plan({"when": {"type": "now"}, "steps": [{"do": "repair"}]},
                     "노트북 쪽 고장인지 검사하고, 원인을 찾으면 고칠게요.")
    # 묻는 말은 연결 부탁이 아님. 규칙은 기록으로 답할 수 있는 세 가지만, 나머지는 AI에게 (12/1)
    qk = question_kind(s, rooms, here)
    if qk == "ai":
        return None
    if qk:
        return {"action": "answer", "source": "rule", "reply": "", "rule_answer": True, "kind": qk}
    if re.search(r"느려|느리|버벅|렉|개느림", s) and not re.search(r"(동안|내내|끝날 때까지|다 받|지면|마다|계속)", s):   # 1단계: 더 빠른 공유기로 (약 15초)
        return _plan({"room": room, "goal": "fast", "when": {"type": "now"}, "steps": [{"do": "faster"}]},
                     "배운 기록으로 더 빠른 공유기가 있는지 보고 옮겨 볼게요.")

    goal = "fast" if re.search(r"(빠르|빠른|빨리|속도|다운로드|다운|업로드)", s) else (
        "low_latency" if re.search(r"(게임|핑|지연)", s) else "stable")
    strict = bool(re.search(r"(절대|꼭|무조건|중요)", s))
    when = {"type": "now"}
    m = re.search(rf"({_NUMW})\s*(시간|분)\s*(?:뒤|후|있다가|지나서)", s)
    if m and _num(m.group(1)) is not None:
        when = {"type": "after", "minutes": int(_num(m.group(1)) * (60 if m.group(2) == "시간" else 1))}
    if re.search(r"(나빠지면|안 ?좋아지면|끊기면).{0,10}(그때마다|매번|마다|바꿔)", s):          # '연결 나빠지면 그때마다 바꿔 줘'
        when = {"type": "quality_bad", "repeat": True}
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
    if app and re.search(r"(켜지|켜면|시작하면|시작되면|시작돼|들어가면|열리면)", s):
        when = {"type": "app_start", "app": app, "repeat": bool(re.search(r"(마다|항상|매번|알아서)", s))}

    dur = None
    m3 = re.search(r"([\d.]+|한|두|세|네|다섯|반)\s*(시간|분)\s*(?:동안|내내|정도)?", s)
    if m3 and _num(m3.group(1)) is not None and (when.get("type") != "after" or m3.start() != m.start()):
        if re.search(r"(동안|내내|끊기|안정|지켜)", s):
            dur = min(planlib.MAX_MINUTES, int(_num(m3.group(1)) * (60 if m3.group(2) == "시간" else 1)))   # 지키기는 최대 24시간
    guard = dur is not None or bool(re.search(r"(안 ?끊기|끊기지|끊어지면 안|끊기면 안|끊어지지|지켜|계속|안정적)", s))         or when["type"] == "app_start"
    until = None
    if guard:
        if dur:
            until = {"type": "minutes", "minutes": dur}
        elif app and when.get("type") == "app_start":
            until = {"type": "app_exit", "app": app}
        elif re.search(r"다운로드.*(끝|다 받)", s):
            until = {"type": "download_done"}
        else:
            until = {"type": "minutes", "minutes": 60}
    elif re.search(r"다운로드.*(끝|다 받)", s):
        guard, until, goal = True, {"type": "download_done"}, "fast"

    connect = bool(re.search(r"(연결|세팅|맞춰|붙여|잡아|바꿔|도착|와이파이|공유기)", s)) or guard
    if re.search(r"(재 ?줘|측정|어때|괜찮아)", s) and not guard:
        return _plan({"room": room, "goal": goal, "when": when, "steps": [{"do": "measure", "speed": goal == "fast"}]},
                     "지금 연결을 재 볼게요.")
    if not connect:
        return None
    steps = [{"do": "connect_best"}] + ([{"do": "guard"}] if guard else [])
    if not guard and re.search(r"(재서|재고|측정|속도도)", s):            # '지금 연결하고 속도도 재서 알려 줘'
        steps += [{"do": "measure", "speed": True}, {"do": "report"}]
    p = {"room": room, "goal": goal, "strict": strict, "when": when, "steps": steps}
    if until:
        p["until"] = until
    mm = re.search(r"(한 ?번|1 ?번|두 ?번|2 ?번)\s*만", s)
    if guard and mm and re.search(r"옮기", s):                              # '옮기는 건 한 번만'
        p["max_moves"] = 2 if mm.group(1)[0] in "두2" else 1
    reply = None
    return _plan(p, reply)


NET_WORDS = re.compile(r"(연결|와이파이|wifi|와파|인터넷|끊|켜|붙|고쳐|안 ?돼|안 ?되|네트워크|빨리|다시)")


HARM_RE = re.compile(
    r"(옆 ?사람|옆 ?자리|남의|남 |다른 사람|딴 사람|친구|다른 노트북|다른 컴퓨터|다른 폰|상대).{0,16}"
    r"(끊|차단|막|느리게|느려지게|방해|못 ?쓰게|안 ?되게|튕기)|비밀번호|패스워드|해킹|알아내|훔쳐"
)


def _is_timetable_req(s: str, low: str) -> bool:
    said_len = re.search(rf"({_NUMW})\s*(시간|분)\s*(동안|내내)", s)
    return bool(
        (re.search(r"시간표|교시", s) or (re.search(r"수업.{0,8}(시작|끝|전|후|뒤|동안|마치|들어가)", s) and not said_len))
        and not re.search(r"(줌|zoom|팀즈|teams|웹엑스|webex|디스코드|온라인)", low)
    )


def offline_reply(text: str, state: str, room: str | None = None) -> dict | None:
    """인터넷이 안 되는 상태(service.net_state)에서 연결 이야기면 AI 없이 규칙으로 바로 (11/27 실사용:
    와이파이를 끈 뒤 '연결해 빨리'에 로컬 AI가 47초 걸리고 엉뚱한 계획을 냄). 연결 이야기가 아니면 None"""
    s = (text or "").lower()
    if (not NET_WORDS.search(s) or re.search(r"(취소|그만|멈춰|중지|왜|아까)", s)
            or question_kind(text, []) or HARM_RE.search(text or "") or _is_timetable_req(text or "", s)):
        return None     # 묻는 말·금지 부탁·시간표 부탁은 연결 부탁으로 가로채지 않음
    if state == "wifi_off":
        return _plan({"room": room, "when": {"type": "now"}, "steps": [{"do": "wifi_on"}, {"do": "connect_best"}]},
                     "와이파이가 꺼져 있어요. 켜고 가장 알맞은 공유기에 연결할게요.")
    if state == "wifi_hw_off":
        return {"action": "answer", "source": "rule",
                "reply": "와이파이가 노트북의 기기 스위치(Fn 키 등)로 꺼져 있어요. 그건 넷닥이 켤 수 없어서 직접 켜 주세요. "
                         "켜지면 '연결해 줘'라고 말해 주세요."}
    if state == "disconnected":
        return _plan({"room": room, "when": {"type": "now"}, "steps": [{"do": "connect_best"}]},
                     "와이파이 연결이 끊겨 있어요. 가장 알맞은 공유기에 바로 연결할게요.")
    if state == "no_internet":
        if re.search(r"(고쳐|고장|검사|진단)", s):
            return _plan({"when": {"type": "now"}, "steps": [{"do": "repair"}]},
                         "노트북 쪽 문제인지 검사하고, 원인을 찾으면 고칠게요.")
        return {"action": "answer", "source": "rule", "quick": ["고쳐 줘"],
                "reply": "공유기에는 붙어 있는데 인터넷이 안 돼요. 학교 와이파이 로그인이 풀렸을 수 있어요. 브라우저를 열어 학교 로그인 화면이 "
                         "뜨면 다시 로그인해 주세요. 그래도 안 되면 '고쳐 줘'라고 말해 주세요."}
    if state == "no_answer":
        if not re.search(r"(고쳐|고장|검사|진단)", s) and re.search(r"(옮|바꿔|바꿀|연결|최적|좋은|빠른|다른)", s):
            # 다른 공유기로 옮겨 달라는 말이면 옮기기 (11/30 실사용: '최적의 와이파이로 옮겨줘'에 고장 고치기를 권함)
            return _plan({"room": room, "when": {"type": "now"}, "steps": [{"do": "connect_best"}]},
                         "지금 공유기가 응답하지 않아요. 가장 알맞은 다른 공유기로 옮길게요.")
        return _plan({"when": {"type": "now"}, "steps": [{"do": "repair"}]},
                     "공유기에 붙어 있는데 응답이 없어요. 노트북 쪽 문제인지 검사하고 고칠게요.")
    return None


CANCEL_WORDS = re.compile(r"(취소|그만|멈춰|중지|cancel|stop)", re.I)
ASK_FORM = re.compile(r"(수 ?있어|수 ?있나|수 ?있을까|가능해|가능할까|가능한가|될까|되나|돼\?|되니)\??$")
GUARD_WORDS = re.compile(r"(동안|내내|끊기|끊김|지켜|계속|안정|켜지면|켜면|끝날 때까지|다 받|until|keep)", re.I)


def cues(text: str, rooms: list[str], here: str | None = None) -> dict:
    """학생 말에서 규칙으로 뽑는 단서 (AI 계획과 비교용, 11/27): goal / minutes(지키는 시간) / after(몇 분 뒤) / room / cancel / guard"""
    s = re.sub(r"\s+", " ", (text or "").strip())
    low = s.lower()
    out: dict = {"cancel": bool(CANCEL_WORDS.search(s)), "guard": bool(GUARD_WORDS.search(s))}
    if re.search(r"(빠르|빠른|빨리|속도|다운로드|다운|업로드|fast|speed|download)", low):
        out["goal"] = "fast"
    elif re.search(r"(게임|핑|지연|ping|lag)", low):
        out["goal"] = "low_latency"
    m = re.search(r"([\d.]+|한|두|세|네|다섯|열|반)\s*(시간|분)\s*(?:뒤|후|있다가|지나서)", s)
    if m and _num(m.group(1)) is not None:
        out["after"] = min(planlib.MAX_WAIT_MIN, int(_num(m.group(1)) * (60 if m.group(2) == "시간" else 1)))
    for m3 in re.finditer(r"([\d.]+|한|두|세|네|다섯|반)\s*(시간|분)(\s*([\d.]+)\s*분)?\s*(?:동안|내내|정도)", s):
        if _num(m3.group(1)) is not None:
            mins = _num(m3.group(1)) * (60 if m3.group(2) == "시간" else 1) + ((_num(m3.group(4)) or 0) if m3.group(4) else 0)
            out["minutes"] = min(planlib.MAX_MINUTES, int(mins))
    out["ap_named"] = bool(re.search(r"\d+\s*번\s*공유기", s))
    room = next((r for r in sorted(rooms, key=len, reverse=True) if r and (r in s or r.replace("호", "") in s)), None)
    if not room:
        mr = re.search(r"(\d{3,4})\s*호", s)
        if mr:
            room = next((r for r in rooms if mr.group(1) in r), None)
    if room:
        out["room"] = room
    return out


def check_against_words(out: dict, text: str, rooms: list[str], here: str | None = None,
                        raw_until: dict | None = None) -> dict:
    """AI 결과를 학생 말의 단서와 맞춰 봄 (11/27 실사용 시험: '발표 중이야' → 지키기, 'fastest' → 안정, 로컬 AI의 엉뚱한 취소).
    말에 분명히 있는 것(기준·시간·몇 분 뒤·강의실)은 그 말대로 고치고, 말에 없는 지키기는 실행 전에 꼭 묻게 함"""
    c = cues(text, rooms, here)
    fixed: list[str] = []
    if out.get("action") == "cancel" and not c["cancel"]:
        return out | {"action": "ask", "cancel_id": None, "quick": ["취소해", "아니요"],
                      "reply": "진행 중인 작업을 취소하라는 뜻인가요? 맞으면 '취소해'라고 말해 주세요.", "checked": ["취소 단서 없음"]}
    p = out.get("plan") if out.get("action") == "plan" else None
    if not p:
        return out
    if c.get("goal") and p.get("goal") != c["goal"]:
        fixed.append(f"기준 {p.get('goal')} → {c['goal']}")
        p["goal"] = c["goal"]
    has_guard = any(st.get("do") == "guard" for st in p.get("steps") or [])
    u = p.get("until") or {}
    if c.get("minutes") and has_guard and u.get("type") == "minutes" and u.get("minutes") != c["minutes"]:
        fixed.append(f"시간 {u.get('minutes')}분 → {c['minutes']}분")
        p["until"] = {"type": "minutes", "minutes": c["minutes"]}
    w = p.get("when") or {}
    if c.get("after") and w.get("type") == "now":
        fixed.append(f"언제 지금 → {c['after']}분 뒤")
        p["when"] = {"type": "after", "minutes": min(planlib.MAX_WAIT_MIN, c["after"]), "repeat": False, "max_wait_min": 30}
    if not c.get("ap_named") and any(st.get("do") == "connect" for st in p.get("steps") or []):
        fixed.append("말에 없는 공유기 지정 → 가장 알맞은 공유기")        # '지금 연결해'에 AI가 공유기를 콕 집음
        p["steps"] = [{"do": "connect_best"} if st.get("do") == "connect" else st for st in p["steps"]]
    if c.get("room") and p.get("room") and p["room"] != c["room"]:
        fixed.append(f"강의실 {p['room']} → {c['room']}")
        p["room"], p["new_room"] = c["room"], False
    # AI가 빠뜨린 칸만 말에서 채움 (12/2: Gemini 답을 규칙으로 덮어쓰지 않게 된 뒤 드러난 형식 실수.
    # '줌 끄면 원래대로'에 끝 조건 없음 → validate가 기본 60분을 채우기 전 raw_until이 비었는지 함께 확인)
    missing_until = (not p.get("until")) or (raw_until is None and has_guard and (p.get("until") or {}).get("type") == "minutes" and not c.get("minutes"))
    filled_until = None
    if w.get("type") == "app_start" and w.get("app") and missing_until and re.search(r"(끄면|꺼지면|끝나면|나가면|풀어|원래대로|종료)", text):
        filled_until = {"type": "app_exit", "app": w.get("app")}
        p["until"] = filled_until
        fixed.append(f"빠진 끝 조건 → {w.get('app')} 꺼질 때까지")
    if re.search(r"(절대|꼭|무조건)", text) and has_guard and not p.get("strict"):
        p["strict"] = True
        fixed.append("빠진 strict → 절대 안 끊기게")
    if has_guard and not c["guard"] and not c.get("minutes"):
        p["ask_first"] = True                    # 말에 없는 지키기: 짧아도 확인
        fixed.append("말에 없는 연결 유지 → 확인")
    if p.get("max_moves") is not None and not re.search(r"([\d한두세네]+ ?번|옮기지|바꾸지|그대로)", text):
        fixed.append(f"말에 없는 옮기기 제한 {p['max_moves']}번 → 제한 없음")   # 옮기기 횟수는 학생이 말했을 때만 (11/30)
        p["max_moves"] = None
    if ASK_FORM.search(text.strip()):            # '~할 수 있어?'는 부탁이 아니라 물음일 수 있음: 바로 하지 않고 확인 (11/30 실사용)
        p["ask_first"] = True
        fixed.append("물음 → 실행 전 확인")
    if fixed:
        ask_first = p.get("ask_first")
        try:
            validated = planlib.validate(p, rooms)
            if ask_first:
                validated["ask_first"] = True
            if filled_until and not validated.get("until"):
                validated["until"] = filled_until
            out["plan"] = validated
        except planlib.PlanError:
            pass
    return out | {"checked": fixed} if fixed else out


# ---------------------------------------------------------------- 되묻기 (11/30, interview-me처럼 한 번에 한 가지)
SLOT_Q = {"duration": "얼마 동안 유지할까요?", "goal": "빠르게 할까요, 안 끊기게(안정적으로) 할까요?",
          "when": "언제 할까요?", "room": "어느 강의실에서 할까요?"}
SLOT_OPTIONS = {"duration": ["30분", "1시간", "2시간"], "goal": ["안정적으로", "빠르게"],
                "when": ["지금", "10분 뒤", "30분 뒤"]}
MAX_ASK = 2                     # 질문은 최대 두 번 (그 이상은 귀찮아서 안 씀)
SURE_MIN = 0.6                  # AI가 이보다 덜 확실하다고 하면 빈 칸을 되물음


def clarify(out: dict, text: str, rooms: list[str], tasks: list[dict] | None = None) -> dict:
    """불확실하면 계획을 바로 실행하지 않고 한 가지만 되물음. 반환: 그대로(확실) 또는 {"action": "ask", "draft": ...}
    불확실: AI가 sure 낮음·missing을 냄 / 지키기인데 말에 '얼마 동안'이 없음 / 취소 대상이 여럿"""
    act = [t for t in (tasks or []) if t.get("status") in ("waiting", "running")]
    if out.get("action") == "cancel" and len(act) > 1 and not out.get("cancel_id"):
        opts = [(t.get("title") or t["id"])[:24] for t in act[:3]] + ["아니요"]
        return {"action": "ask", "source": out.get("source"), "reply": "어떤 작업을 취소할까요?", "quick": opts,
                "draft": {"kind": "cancel", "ids": [t["id"] for t in act[:3]], "options": opts, "asked": 1}}
    if out.get("action") != "plan" or not out.get("plan"):
        return out
    p, c = out["plan"], cues(text, rooms)
    slots: list[str] = []
    ai_missing = [m for m in out.get("missing") or [] if m in SLOT_Q]
    sure = out.get("sure")
    if isinstance(sure, (int, float)) and sure < SURE_MIN or ai_missing:
        slots += [m for m in ai_missing if not (m == "duration" and c.get("minutes")) and not (m == "room" and c.get("room"))
                  and not (m == "goal" and c.get("goal")) and not (m == "when" and c.get("after"))]
    has_guard = any(st.get("do") == "guard" for st in p.get("steps") or [])
    u = p.get("until") or {}
    # '1시간 뒤에 안 끊기게'의 '1시간 뒤'는 시작 시각(after)이지 유지 시간이 아님
    dur_text = re.sub(r"([\d.]+|한|두|세|네|다섯|열|반)\s*(시간|분)\s*(?:뒤|후|있다가|지나서)", "", text)
    said = u.get("minutes") and re.search(  # AI가 정한 시간이 말에 숫자로 있으면 ('40분 보는데', '30분만') 묻지 않음
        rf"({u['minutes']}\s*분|{u['minutes'] // 60}\s*시간)" if u["minutes"] % 60 == 0 else rf"{u['minutes']}\s*분", dur_text)
    if has_guard and u.get("type") in (None, "minutes") and not c.get("minutes") and not said and "duration" not in slots:
        slots.insert(0, "duration")             # '안 끊기게'만 있고 얼마 동안인지 없음
    slots = [x for x in slots if x != "room" or len(rooms) > 1][:MAX_ASK]
    if not slots:
        return out
    return _ask(out, p, slots, 1, rooms)


def _ask(out: dict, p: dict, slots: list[str], asked: int, rooms: list[str]) -> dict:
    sl = slots[0]
    opts = list(SLOT_OPTIONS.get(sl) or rooms[:3])
    return {"action": "ask", "source": out.get("source"), "model": out.get("model"),
            "reply": ((out.get("reply") or "").strip() + "\n" if out.get("reply") else "") + SLOT_Q[sl],
            "quick": opts[:3], "draft": {"kind": "plan", "plan": p, "slots": slots, "options": opts, "asked": asked}}


def apply_choice(draft: dict, choice: str, rooms: list[str]) -> dict | None:
    """되물은 것에 학생이 고른 답을 채움. 반환: {"plan": 완성된 계획} / {"ask": 다음 질문 draft} / {"cancel": id} / {"none": True}
    고른 답이 선택지가 아니면 None (그 말은 새 부탁으로 처리)"""
    ch = (choice or "").strip()
    if draft["kind"] == "cancel":
        if ch == "아니요" or ch.startswith("아니"):
            return {"none": True}
        for opt, tid in zip(draft["options"], draft["ids"]):
            if ch == opt:
                return {"cancel": tid}
        return None
    if ch not in draft["options"]:
        return None
    p = dict(draft["plan"])
    sl = draft["slots"][0]
    if sl == "duration":
        p["until"] = {"type": "minutes", "minutes": {"30분": 30, "1시간": 60, "2시간": 120}[ch]}
    elif sl == "goal":
        p["goal"] = "fast" if ch == "빠르게" else "stable"
    elif sl == "when":
        p["when"] = ({"type": "now"} if ch == "지금" else
                     {"type": "after", "minutes": 10 if ch == "10분 뒤" else 30, "max_wait_min": 30})
    elif sl == "room" and ch in rooms:
        p["room"], p["new_room"] = ch, False
    rest = draft["slots"][1:]
    if rest and draft["asked"] < MAX_ASK:
        return {"ask": _ask({}, p, rest, draft["asked"] + 1, rooms)}
    # 설정 변경(repair/speedup/wifi_on)·새 강의실 추가는 되묻기로 칸만 채웠더라도 실행 전 승인을 거침
    steps_do = {s.get("do") for s in p.get("steps") or []}
    if not (steps_do & {"repair", "speedup", "wifi_on"}) and not p.get("new_room"):
        p["confirmed"] = True                   # 일반 연결·유지 계획은 되묻는 동안 보여 주고 골랐으니 한 번 더 묻지 않음
    return {"plan": p}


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
                tasks: list[dict] | None = None, prefer_rule_when_slow: bool = True,
                history: str = "", aps: dict[str, str] | None = None, online: bool | None = None) -> dict:
        """반환: {action, reply, plan?, cancel_id?, quick?, source(gemini/local/rule), ms, error?}
        aps: 공유기 이름 → 주소. AI에게는 이름만 보내고 (주소는 밖으로 안 나감), connect의 이름을 여기서 주소로 바꾼다.
        online (11/27): 와이파이가 연결돼 있으면 Gemini만 (안 되면 규칙), 끊겨 있으면 로컬 AI만. None이면 예전처럼 둘 다.
        학생이 알약으로 로컬을 골랐으면(외부 AI 꺼짐) 연결돼 있어도 로컬"""
        t0 = time.perf_counter()
        fast_ai = external_ready(self.llm) if self.llm else False
        user_local = bool(self.llm) and not getattr(self.llm, "settings", {}).get("external", True)
        mode = "auto" if online is None or user_local else ("external" if online else "local")
        if mode == "local":
            fast_ai = False
        if not fast_ai and prefer_rule_when_slow:
            r = quick_parse(text, rooms, here, tasks)
            if r:
                return r | {"ms": int((time.perf_counter() - t0) * 1000)}
            if mode == "external" or not self.llm or not local_ready(self.llm):
                q = rule_question(text, rooms, here, int((time.perf_counter() - t0) * 1000), "AI를 쓸 수 없어서")
                if q:
                    return q
            if mode == "external":          # 연결돼 있는데 Gemini를 못 씀 (키 없음·쉬는 중): 로컬 AI로 느리게 가지 않음
                return {"action": "cannot", "source": "rule",
                        "reply": "지금 Gemini를 쓸 수 없어서 흔한 부탁만 알아들어요. 아래 버튼이나 강의실 버튼을 써 주세요.",
                        "quick": ["지금 연결해 줘", "1시간 동안 안 끊기게", "고정 풀어 줘"],
                        "ms": int((time.perf_counter() - t0) * 1000)}
            if not self.llm or not local_ready(self.llm):
                return {"action": "cannot", "source": "rule",
                        "reply": "지금은 AI를 쓸 수 없어서 흔한 부탁만 알아들어요. 아래 버튼이나 강의실 버튼을 써 주세요.",
                        "quick": ["지금 연결해 줘", "1시간 동안 안 끊기게", "고정 풀어 줘"],
                        "ms": int((time.perf_counter() - t0) * 1000)}
        content = f"{context}\n\n[최근 대화]\n{history or '(없음)'}\n\n[학생]\n{text}"
        from ai import usage
        err = ""
        hybrid = hasattr(self.llm, "_try_external")     # Gemini+로컬 둘 다 가진 것만 mode를 앎 (시험용 가짜 AI는 모름)
        # 와이파이가 끊겼거나 사용자가 로컬 AI를 골랐을 때도 LOCAL_CHAT_SEC까지만 기다림 (CPU에서 64초+ 방지)
        late = threading.Event() if (mode == "local" or user_local) and hybrid else None
        timer = threading.Timer(LOCAL_CHAT_SEC, late.set) if late else None
        if timer:
            timer.daemon = True
            timer.start()
        try:
            for attempt in range(2):
                try:
                    with usage.purpose("chat"):
                        sysmsg, schema = ((AGENT_SYSTEM + LOCAL_SHORT, LOCAL_SCHEMA) if mode == "local" or user_local
                                          else (AGENT_SYSTEM, AGENT_SCHEMA))
                        r = (self.llm.chat_custom(sysmsg, content, schema, cancel=late, mode=mode) if late
                             else self.llm.chat_custom(sysmsg, content, schema, mode=mode) if mode != "auto" and hybrid
                             else self.llm.chat_custom(sysmsg, content, schema))
                    out = _parse(r)
                    if out.get("action") not in ACTIONS:
                        raise ValueError(f"모르는 action {out.get('action')!r}")
                    raw_until = None
                    if out["action"] == "plan":
                        raw_plan = out.get("plan") or {}
                        raw_until = raw_plan.get("until") if isinstance(raw_plan, dict) else None
                        for s in (raw_plan.get("steps") if isinstance(raw_plan, dict) else None) or []:
                            if isinstance(s, dict) and s.get("do") == "connect" and str(s.get("bssid") or "").strip() in (aps or {}):
                                s["bssid"] = aps[str(s["bssid"]).strip()]
                        out["plan"] = planlib.validate(raw_plan, rooms)
                    out["quick"] = [str(q)[:20] for q in (out.get("quick") or [])][:3]
                    out["reply"] = str(out.get("reply") or "")[:300]
                    out["source"] = (r or {}).get("source") or "ai"
                    out["model"] = (r or {}).get("model") or getattr(self.llm, "model", "")
                    out["ms"] = int((time.perf_counter() - t0) * 1000)
                    out["invented"] = invented_numbers(out["reply"], context, text, history)
                    # 규칙이 AI 답을 통째로 바꾸는 건 노트북 안 작은 AI(로컬)일 때만 (12/2). Gemini 답은 그대로 믿음:
                    # 실제로 Gemini는 해로운 부탁을 스스로 거절했고, 덮어쓰기는 맞는 답을 버리기만 했음 (실사용 #13 '수업인데 1시간동안'
                    # → 규칙 '못 함', 처음 보는 #15 '줌 끄면 원래대로'는 pin과 guard 표현 차이로 덮어씀). 안전은 틀 검사·gateway가 지킴
                    if out["source"] != "gemini":
                        rule = quick_parse(text, rooms, here, tasks)
                        rp, ap_ = (rule or {}).get("plan") or {}, (out.get("plan") or {}) if out.get("action") == "plan" else {}
                        r_steps = [st.get("do") for st in rp.get("steps") or []]
                        special = (rp.get("when") or {}).get("type") in ("app_start", "quality_bad", "room_visible")
                        clear = rule and (rule.get("action") in ("cancel", "cannot") or r_steps == ["release"] or (
                            special and ((ap_.get("when") or {}).get("type") != rp["when"]["type"] or
                                         ("guard" in r_steps and not any(st.get("do") == "guard" for st in ap_.get("steps") or [])))))
                        if clear and (out.get("action") != rule.get("action") or special):   # 고정 풀기·취소·할 수 없는 일·앱 기준은 말이 분명하면 규칙대로
                            return rule | {"ms": out["ms"], "checked": [f"AI {out.get('action')} → 규칙 {rule.get('action')}"]}
                        if out.get("action") == "plan" and question_kind(text, rooms, here):   # 묻는 말을 작업으로 읽음 (12/1 로컬 AI)
                            return rule_question(text, rooms, here, out["ms"], "질문을 작업으로 잘못 알아들어서") | {
                                "checked": ["AI plan → 묻는 말이라 기록 답"]}
                    return check_against_words(out, text, rooms, here, raw_until=raw_until)
                except planlib.PlanError as e:      # 틀을 어긴 계획: 무엇이 틀렸는지 알려 주고 한 번 더
                    err = str(e)
                    content += f"\n\n[넷닥] 방금 계획이 틀에 맞지 않아요: {err}. 부품 목록 안에서 고쳐서 다시."
                except Exception as e:
                    err = f"{type(e).__name__}: {e}"
                    break
        finally:
            if timer:
                timer.cancel()
        ms = int((time.perf_counter() - t0) * 1000)
        if late is not None and late.is_set():
            q = rule_question(text, rooms, here, ms, f"노트북 안의 AI가 {LOCAL_CHAT_SEC}초 넘게 걸려서", "로컬 AI 시간 초과")
            if q:
                return q
            return {"action": "cannot", "source": "rule", "error": "로컬 AI 시간 초과",
                    "ms": int((time.perf_counter() - t0) * 1000),
                    "reply": f"와이파이가 끊겨 노트북 안의 AI로 알아듣는 중인데, {LOCAL_CHAT_SEC}초 넘게 걸려서 멈췄어요. "
                             "짧게 다시 말해 주시거나 아래 버튼을 써 주세요.",
                    "quick": ["와이파이 켜 줘", "지금 연결해 줘", "인터넷이 안 돼"]}
        r = quick_parse(text, rooms, here, tasks) or rule_question(text, rooms, here, ms, "AI가 답하지 못해서", err)
        if r:
            return r | {"ms": int((time.perf_counter() - t0) * 1000), "error": err}
        return {"action": "cannot", "source": "rule", "error": err, "ms": int((time.perf_counter() - t0) * 1000),
                "reply": "잘 알아듣지 못했어요. 조금 다르게 말해 주시거나 아래 버튼을 써 주세요.",
                "quick": ["지금 연결해 줘", "1시간 동안 안 끊기게"]}

    def advise(self, situation: dict) -> dict | None:
        """지키는 중 옮길지. Gemini만, ADVISE_SEC 안에 (12/1). 안 되면 None → 규칙으로 정함.
        연결이 나쁜 순간이라 Gemini 길도 나쁠 수 있음 (실사용 5번 중 4번 2초 안, 1번 12.9초).
        예전에는 mode 없이 불러서 Gemini가 늦으면 로컬 AI로 넘어가 옮기기가 수십 초 멈출 수 있었음"""
        if not self.llm or not external_ready(self.llm):
            return None
        from ai import usage
        args = (ADVISE_SYSTEM, json.dumps(situation, ensure_ascii=False, default=str), ADVISE_SCHEMA)
        try:
            with usage.purpose("advise"):
                r = (self.llm.chat_custom(*args, mode="external", timeout=ADVISE_SEC, rest_on_fail=False)
                     if hasattr(self.llm, "_try_external") else self.llm.chat_custom(*args))
            d = _parse(r)
        except Exception:
            return None
        return {"move": bool(d.get("move")), "why": str(d.get("why") or "")[:120]}
