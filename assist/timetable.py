"""시간표. 학생이 붙여 넣은 글(또는 사진)을 생성형 AI가 읽고, AI가 없으면 규칙으로 읽는다.

한 줄 = {day: 0(월)~6(일), start: "09:00", end: "10:15", subject, room}
교시만 적혀 있으면 1교시 = 09:00부터 1시간 간격, 수업 50분으로 본다 (학교마다 다르면 고쳐 쓰면 됨).
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

DAYS = "월화수목금토일"
FIRST_PERIOD = 9           # 1교시 시작 시각
PERIOD_MIN = 50

TIMETABLE_SCHEMA = {
    "type": "object",
    "properties": {"entries": {"type": "array", "items": {"type": "object", "properties": {
        "day": {"type": "string", "enum": list(DAYS)}, "start": {"type": "string"}, "end": {"type": "string"},
        "subject": {"type": "string"}, "room": {"type": "string"}},
        "required": ["day", "start", "end", "subject"]}},
        "note": {"type": "string"}},
    "required": ["entries"],
}

_TIME = r"(\d{1,2})[:시]\s*(\d{2})?\s*분?"
_LINE = re.compile(
    rf"^\s*(?P<days>[월화수목금토일](?:\s*[,/·]?\s*[월화수목금토일])*)(?:요일)?\s+"
    rf"(?:(?P<t1>{_TIME})\s*[-~]\s*(?P<t2>{_TIME})|(?P<p1>\d{{1,2}})(?:\s*[-~]\s*(?P<p2>\d{{1,2}}))?\s*교시)\s+"
    r"(?P<rest>.+?)\s*$")
_ROOM = re.compile(r"(\S*\d{2,4}\s*호?|\S*(?:관|동|층)\S*|도서관\S*|온라인|비대면)$")


def _hm(h: str, m: str | None) -> str:
    return f"{int(h):02d}:{int(m or 0):02d}"


def _period(p: int, end: bool = False) -> str:
    t = datetime(2000, 1, 1, FIRST_PERIOD) + timedelta(hours=p - 1, minutes=PERIOD_MIN if end else 0)
    return t.strftime("%H:%M")


def clean(rows: list[dict]) -> list[dict]:
    """AI나 규칙이 읽은 줄 정리: 요일·시각 모양 확인, 끝이 시작보다 늦게, 같은 줄 하나로"""
    out, seen = [], set()
    for r in rows or []:
        d = r.get("day")
        day = DAYS.index(d) if isinstance(d, str) and d in DAYS else (int(d) if str(d).isdigit() else None)
        try:
            s = datetime.strptime(str(r.get("start")), "%H:%M")
            e = datetime.strptime(str(r.get("end")), "%H:%M")
        except ValueError:
            continue
        if day is None or not 0 <= day <= 6 or e <= s:
            continue
        row = {"day": day, "start": s.strftime("%H:%M"), "end": e.strftime("%H:%M"),
               "subject": str(r.get("subject") or "").strip()[:30], "room": str(r.get("room") or "").strip()[:30]}
        key = (row["day"], row["start"], row["subject"])
        if key not in seen and row["subject"]:
            seen.add(key)
            out.append(row)
    return sorted(out, key=lambda r: (r["day"], r["start"]))


def parse_rule(text: str) -> list[dict]:
    """'월 09:00-10:15 리눅스 아리관306호', '화목 3-4교시 자료구조 아리관305' 같은 줄"""
    rows = []
    for line in (text or "").splitlines():
        m = _LINE.match(line.replace("요일", " ").replace("  ", " "))
        if not m:
            continue
        g = m.groupdict()
        if g["t1"]:
            a = re.match(_TIME, g["t1"])
            b = re.match(_TIME, g["t2"])
            start, end = _hm(*a.groups()), _hm(*b.groups())
        else:
            p1 = int(g["p1"])
            p2 = int(g["p2"] or p1)
            start, end = _period(p1), _period(p2, end=True)
        rest = g["rest"].strip()
        rm = _ROOM.search(rest)
        room = rm.group(1).strip() if rm and rm.start() > 0 else ""
        subject = rest[: rm.start()].strip() if room else rest
        for d in re.findall(r"[월화수목금토일]", g["days"]):
            rows.append({"day": d, "start": start, "end": end, "subject": subject, "room": room.replace(" ", "")})
    return clean(rows)


def occurrences(rows: list[dict], now: datetime, days: int = 7):
    """지금부터 days일 안의 수업 (시작, 끝, 줄) 시작 순서"""
    out = []
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for k in range(-1, days + 1):
        day = base + timedelta(days=k)
        for r in rows:
            if r["day"] != day.weekday():
                continue
            h, m = map(int, r["start"].split(":"))
            h2, m2 = map(int, r["end"].split(":"))
            out.append((day.replace(hour=h, minute=m), day.replace(hour=h2, minute=m2), r))
    return sorted(out, key=lambda x: x[0])


def next_class(rows: list[dict], now: datetime, subject: str | None = None, edge: str = "start",
               offset_min: int = 0):
    """다음에 올 그 수업의 시작(또는 끝) + offset 시각과 줄. 지금 듣는 수업의 끝도 '다음 끝'으로 침"""
    for s, e, r in occurrences(rows, now):
        if subject and subject not in r["subject"] and r["subject"] not in subject:
            continue
        t = (s if edge == "start" else e) + timedelta(minutes=offset_min)
        if t >= now - timedelta(minutes=1):
            return t, r
    return None, None


def current_class(rows: list[dict], now: datetime):
    for s, e, r in occurrences(rows, now, days=1):
        if s <= now < e:
            return s, e, r
    return None


def today_text(rows: list[dict], now: datetime) -> str:
    rs = [r for r in rows if r["day"] == now.weekday()]
    if not rs:
        return "오늘 수업 없음"
    return ", ".join(f"{r['start']}~{r['end']} {r['subject']}" + (f"({r['room']})" if r["room"] else "") for r in rs)


def table_text(rows: list[dict]) -> str:
    return "\n".join(f"{DAYS[r['day']]} {r['start']}~{r['end']} {r['subject']} {r['room']}".strip() for r in rows)
