"""작업 취소 (화면의 취소 버튼 → Job.cancel_ev)

- 설정을 바꾸기 전(검사, AI 판단, 측정)에는 바로 멈춘다: Job.emit이 JobCancelled를 던짐
- 설정을 바꾸기 시작한 뒤에는 끊지 않는다: 지금 처방은 확인(실패하면 되돌림)까지 마치고,
  처방·시도 사이에서 requested()를 보고 다음 것을 하지 않는다 (공유기 묶음 풀기 같은 뒷정리는 그대로 함)
"""
from __future__ import annotations

import threading

_local = threading.local()


class JobCancelled(BaseException):
    """Exception이 아니라서 '한 처방의 오류가 전체를 멈추지 않게' 같은 except Exception에 걸리지 않는다"""


def bind(event: threading.Event | None) -> None:
    """작업 스레드가 시작할 때 자기 취소 표시를 묶어 둔다"""
    _local.ev = event


def requested() -> bool:
    ev = getattr(_local, "ev", None)
    return bool(ev is not None and ev.is_set())
