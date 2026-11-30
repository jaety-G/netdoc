"""작업 계획 틀과 검사기. 생성형 AI가 학생의 말을 이 틀로 조립하고, 실행기는 검사를 통과한 계획만 실행한다.

정해진 모드는 없다. 부품만 있다:
  when    언제 시작할지   now / after(몇 분 뒤) / at(몇 시) / class(수업 시작·끝 기준) / room_visible(그 강의실 공유기가 보이면)
                          / app_start(줌 등이 켜지면) / quality_bad(연결이 나빠지면)     + repeat(그때마다 다시)
  steps   무엇을          connect_best / connect / pin / release / measure / notify / guard / repair / speedup / report
                          / wifi_on(꺼진 와이파이 켜기, 11/27)
  until   얼마 동안(지키기) minutes / app_exit / download_done / class_end / manual(취소할 때까지, 최대 24시간)
  goal    기준            stable(끊김·지연) / fast(속도) / low_latency(지연)      strict: "절대"처럼 더 엄격하게
  limits  제한            max_moves(지키는 동안 공유기를 옮기는 최대 횟수)
AI가 틀에 없는 부품이나 범위 밖 값을 쓰면 계획 전체를 거절한다 (명령을 아무렇게나 돌리지 못하게).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

WHEN = ("now", "after", "at", "class", "room_visible", "app_start", "quality_bad")
STEPS = ("connect_best", "connect", "pin", "release", "measure", "notify", "guard", "repair", "speedup", "report",
         "wifi_on")
UNTIL = ("minutes", "app_exit", "download_done", "class_end", "manual")
GOALS = ("stable", "fast", "low_latency")
# 앱 이름 → 지켜볼 프로세스 (gateway/readonly.py PROCS 안에서만)
APPS = {"zoom": ["Zoom"], "teams": ["ms-teams", "Teams"], "discord": ["Discord"],
        "webex": ["CiscoCollabHost", "webexmta"], "obs": ["obs64"], "game": ["steam", "EpicGamesLauncher"]}
APP_KO = {"zoom": "줌", "teams": "팀즈", "discord": "디스코드", "webex": "웹엑스", "obs": "OBS", "game": "게임"}
APP_SUBJ = {"zoom": "줌이", "teams": "팀즈가", "discord": "디스코드가", "webex": "웹엑스가", "obs": "OBS가", "game": "게임이"}
MAX_MINUTES = 24 * 60
MAX_WAIT_MIN = 12 * 60
MAX_STEPS = 6
MAC_RE = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
HHMM_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")

# AI에게 주는 JSON 스키마 (Gemini responseSchema / Ollama format 둘 다 되는 모양)
PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "room": {"type": "string"},
        "goal": {"type": "string", "enum": list(GOALS)},
        "strict": {"type": "boolean"},
        "when": {"type": "object", "properties": {
            "type": {"type": "string", "enum": list(WHEN)},
            "minutes": {"type": "integer"}, "time": {"type": "string"}, "subject": {"type": "string"},
            "edge": {"type": "string", "enum": ["start", "end"]}, "offset_min": {"type": "integer"},
            "app": {"type": "string", "enum": list(APPS)}, "repeat": {"type": "boolean"},
            "max_wait_min": {"type": "integer"}}, "required": ["type"]},
        "steps": {"type": "array", "items": {"type": "object", "properties": {
            "do": {"type": "string", "enum": list(STEPS)}, "bssid": {"type": "string"}, "text": {"type": "string"},
            "speed": {"type": "boolean"}}, "required": ["do"]}},
        "until": {"type": "object", "properties": {
            "type": {"type": "string", "enum": list(UNTIL)}, "minutes": {"type": "integer"},
            "app": {"type": "string", "enum": list(APPS)}}, "required": ["type"]},
        "max_moves": {"type": "integer"},
        "keep_pin": {"type": "boolean"},
    },
    "required": ["when", "steps"],
}


class PlanError(ValueError):
    pass


def _int(x, lo: int, hi: int, name: str) -> int:
    try:
        v = int(x)
    except (TypeError, ValueError):
        raise PlanError(f"{name}: 숫자가 아님 ({x!r})")
    if not lo <= v <= hi:
        raise PlanError(f"{name}: {lo}~{hi} 범위 밖 ({v})")
    return v


def _text(x, n: int) -> str:
    s = re.sub(r"[\x00-\x1f]", " ", str(x or "")).strip()
    return s[:n]


def validate(p: dict, rooms: list[str] | None = None) -> dict:
    """AI가 만든 계획 → 깨끗한 계획. 틀에 안 맞으면 PlanError (무엇이 틀렸는지 한국어로)"""
    if not isinstance(p, dict):
        raise PlanError("계획이 객체가 아님")
    out: dict = {"title": _text(p.get("title"), 40)}
    goal = p.get("goal") or "stable"
    if goal not in GOALS:
        raise PlanError(f"goal: 모르는 기준 ({goal})")
    out["goal"] = goal
    out["strict"] = bool(p.get("strict"))
    room = _text(p.get("room"), 30)
    if room and rooms is not None and room not in rooms:
        out["new_room"] = True                    # 처음 듣는 강의실: 실행할 때 강의실 목록에 추가
    out["room"] = room or None

    w = p.get("when") or {}
    if not isinstance(w, dict) or w.get("type") not in WHEN:
        raise PlanError(f"when.type: 모르는 시작 조건 ({(w or {}).get('type') if isinstance(w, dict) else w})")
    wt = w["type"]
    when = {"type": wt, "repeat": bool(w.get("repeat"))}
    if wt == "after":
        when["minutes"] = _int(w.get("minutes"), 0, MAX_WAIT_MIN, "when.minutes")
    elif wt == "at":
        t = str(w.get("time") or "")
        if not HHMM_RE.match(t):
            raise PlanError(f"when.time: 시:분 모양이 아님 ({t!r})")
        when["time"] = t
    elif wt == "class":
        when["subject"] = _text(w.get("subject"), 30) or None
        when["edge"] = w.get("edge") if w.get("edge") in ("start", "end") else "start"
        when["offset_min"] = _int(w.get("offset_min", 0), -120, 120, "when.offset_min")
    elif wt == "app_start":
        if w.get("app") not in APPS:
            raise PlanError(f"when.app: 지켜볼 수 없는 프로그램 ({w.get('app')})")
        when["app"] = w["app"]
    elif wt == "room_visible" and not room:
        raise PlanError("room_visible에는 강의실(room)이 필요함")
    if wt in ("room_visible", "app_start", "quality_bad", "class", "after", "at"):
        when["max_wait_min"] = _int(w.get("max_wait_min", 180 if wt != "after" else 30), 1, MAX_WAIT_MIN,
                                    "when.max_wait_min")
    if when["repeat"] and wt not in ("app_start", "quality_bad", "room_visible", "class"):
        when["repeat"] = False                   # '5분 뒤'를 반복하는 일은 없음
    out["when"] = when

    steps = p.get("steps") or []
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise PlanError(f"steps: 1~{MAX_STEPS}개여야 함 ({len(steps) if isinstance(steps, list) else '목록 아님'})")
    clean = []
    for i, s in enumerate(steps):
        if not isinstance(s, dict) or s.get("do") not in STEPS:
            raise PlanError(f"steps[{i}].do: 모르는 행동 ({(s or {}).get('do') if isinstance(s, dict) else s})")
        c = {"do": s["do"]}
        if s["do"] == "connect":
            b = str(s.get("bssid") or "").lower().replace("-", ":")
            if not MAC_RE.match(b):
                raise PlanError(f"steps[{i}].bssid: 공유기 주소 모양이 아님 ({s.get('bssid')!r})")
            c["bssid"] = b
        if s["do"] == "notify":
            c["text"] = _text(s.get("text"), 120)
            if not c["text"]:
                raise PlanError(f"steps[{i}].text: 알릴 말이 비었음")
        if s["do"] == "measure":
            c["speed"] = bool(s.get("speed"))
        clean.append(c)
    if sum(1 for c in clean if c["do"] == "guard") > 1:
        raise PlanError("guard는 계획에 한 번만")
    out["steps"] = clean

    u = p.get("until")
    if any(c["do"] == "guard" for c in clean):
        u = u or {"type": "minutes", "minutes": 60}
        if not isinstance(u, dict) or u.get("type") not in UNTIL:
            raise PlanError(f"until.type: 모르는 끝 조건 ({(u or {}).get('type') if isinstance(u, dict) else u})")
        until = {"type": u["type"]}
        if u["type"] == "minutes":
            until["minutes"] = _int(u.get("minutes"), 1, MAX_MINUTES, "until.minutes")
        if u["type"] == "app_exit":
            app = u.get("app") or when.get("app")
            if app not in APPS:
                raise PlanError("until.app_exit에는 프로그램(app)이 필요함")
            until["app"] = app
        out["until"] = until
    elif u:
        out["until"] = None                     # 지키기가 없으면 '얼마 동안'은 의미 없음
    out["max_moves"] = _int(p.get("max_moves", 3), 0, 10, "max_moves")
    out["keep_pin"] = bool(p.get("keep_pin"))
    if not out["title"]:
        out["title"] = describe(out)[:40]
    return out


def resolve(p: dict, now: datetime) -> dict:
    """상대 시각을 절대 시각으로 (계획을 만든 순간 기준). '5분 뒤'는 넷닥을 다시 켜도 같은 시각"""
    w = dict(p["when"])
    if w["type"] == "after":
        w["at_ts"] = (now + timedelta(minutes=w["minutes"])).isoformat(timespec="seconds")
    elif w["type"] == "at":
        h, m = map(int, w["time"].split(":"))
        t = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if t < now - timedelta(minutes=1):
            t += timedelta(days=1)
        w["at_ts"] = t.isoformat(timespec="seconds")
    return dict(p, when=w)


STEP_KO = {"connect_best": "가장 알맞은 공유기에 연결", "connect": "고른 공유기에 연결", "pin": "지금 공유기에 고정",
           "release": "고정 풀기", "measure": "연결 품질 재기", "notify": "알리기", "guard": "지키기",
           "repair": "고장 고치기", "speedup": "속도 개선", "report": "결과 알려 주기", "wifi_on": "와이파이 켜기"}
GOAL_KO = {"stable": "안정적인", "fast": "빠른", "low_latency": "지연이 적은"}


def describe(p: dict) -> str:
    """학생에게 보여 줄 한 줄 ('5분 뒤 아리관306호에서 가장 안정적인 공유기에 연결하고 1시간 지킬게요')"""
    w = p.get("when") or {}
    room = p.get("room")
    t = w.get("type")
    when = {"now": "지금", "after": f"{w.get('minutes')}분 뒤", "at": f"{w.get('time')}에",
            "quality_bad": "연결이 나빠지면", "room_visible": f"{room} 공유기가 보이면",
            "app_start": f"{APP_SUBJ.get(w.get('app'), w.get('app'))} 켜지면"}.get(t, "")
    if t == "class":
        subj = w.get("subject") or "다음 수업"
        off = int(w.get("offset_min") or 0)
        edge = "시작" if w.get("edge") != "end" else "끝"
        when = f"{subj} {edge} {abs(off)}분 {'전' if off < 0 else '뒤'}에" if off else f"{subj} {edge}할 때"
    if w.get("repeat"):
        when += " (그때마다)"
    parts = []
    for s in p.get("steps") or []:
        d = s["do"]
        if d == "connect_best":
            parts.append(f"{room + '에서 ' if room else ''}가장 {GOAL_KO.get(p.get('goal'), '알맞은')} 공유기에 연결")
        elif d == "notify":
            parts.append(f"'{s.get('text')}' 알리기")
        elif d == "guard":
            u = p.get("until") or {}
            dur = {"minutes": _dur(u.get("minutes")), "app_exit": f"{APP_KO.get(u.get('app'), '')} 끝날 때까지",
                   "download_done": "다운로드가 끝날 때까지", "class_end": "수업 끝날 때까지",
                   "manual": "그만하라고 할 때까지"}.get(u.get("type"), "")
            parts.append(f"{dur} {'절대 안 끊기게 ' if p.get('strict') else ''}지키기 (옮기기 최대 {p.get('max_moves', 3)}번)")
        else:
            parts.append(STEP_KO[d])
    return f"{when} " + ", ".join(parts)


def _dur(m) -> str:
    m = int(m or 0)
    if m and m % 60 == 0:
        return f"{m // 60}시간 동안"
    if m > 60:
        return f"{m // 60}시간 {m % 60}분 동안"
    return f"{m}분 동안"


def needs_confirm(p: dict) -> bool:
    """실행 전에 한 줄로 물을 계획: 오래 지키기, 반복, 설정을 바꾸는 고치기·속도 개선, 특정 공유기 고정 유지,
    처음 듣는 강의실 (11/27 시험: AI가 '아리관999호'를 묻지 않고 새로 만듦)"""
    if p.get("confirmed"):                          # 되묻기(agent.clarify)에서 학생이 이미 골랐음
        return False
    if p.get("new_room") or p.get("ask_first"):     # ask_first: AI가 말에 없는 지키기를 넣음 (agent.check_against_words)
        return True
    for s in p.get("steps") or []:
        if s["do"] in ("repair", "speedup", "wifi_on"):     # PC 설정을 바꿈 (와이파이 켜기는 P14)
            return True
        if s["do"] == "guard":
            u = p.get("until") or {}
            if u.get("type") != "minutes" or int(u.get("minutes") or 0) >= 30:
                return True
    return bool((p.get("when") or {}).get("repeat") or p.get("keep_pin"))


def changes_connection(p: dict) -> bool:
    return any(s["do"] in ("connect_best", "connect", "pin", "release", "guard", "repair", "speedup", "wifi_on")
               for s in p.get("steps") or [])
