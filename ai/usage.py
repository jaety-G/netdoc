"""AI 호출 기록: 어떤 일에(purpose) 어느 AI가(source, model) 몇 초 걸려(ms) 성공했는지(ok)

HybridClient(ai/gemini.py)가 모든 호출을 여기로 보낸다 → 저장소 ai_calls 표 → 개발 도구의 'AI 사용 집계'.
purpose는 부르는 쪽이 `with usage.purpose("guide"):`로 정한다 (같은 스레드 안에서만 유효).
"""
from __future__ import annotations

import contextlib
import contextvars

_purpose: contextvars.ContextVar[str] = contextvars.ContextVar("ai_purpose", default="")

PURPOSE_KO = {"diagnose": "원인 판단", "probe_plan": "정밀 진단 계획", "probe_followup": "추가 검사 이어 하기",
              "guide": "직접 고치는 방법", "symptom": "증상 읽기", "speed_plan": "속도 처방 순서",
              "campus": "캠퍼스 추천", "chat": "비서 대화", "timetable": "시간표 읽기",
              "advise": "지키는 중 판단", "": "기타"}


@contextlib.contextmanager
def purpose(name: str):
    tok = _purpose.set(name)
    try:
        yield
    finally:
        _purpose.reset(tok)


def current() -> str:
    return _purpose.get()
