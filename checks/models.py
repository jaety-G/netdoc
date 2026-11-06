"""검사 결과 표준 형식 (Finding)."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Status(str, Enum):
    NORMAL = "normal"
    WARNING = "warning"
    PROBLEM = "problem"
    ERROR = "error"  # 검사 자체를 실행하지 못함 (네트워크 문제 아님)

    @property
    def ko(self) -> str:
        return {"normal": "정상", "warning": "주의", "problem": "문제", "error": "오류"}[self.value]

    @property
    def rank(self) -> int:
        return {"error": -1, "normal": 0, "warning": 1, "problem": 2}[self.value]


@dataclass
class Finding:
    id: str                      # C01 ~ C10
    name: str                    # 화면·LLM에 쓰는 짧은 이름
    status: Status
    summary: str                 # 한 줄 요약 (LLM 입력, 결과 카드)
    evidence: str = ""           # 자세한 근거 (화면 펼치기, 신고서)
    metrics: dict = field(default_factory=dict)
    raw_ref: str = ""            # runs/<run_id>/<id>.json
    duration_ms: int = 0

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "status": self.status.value,
            "status_ko": self.status.ko,
            "summary": self.summary,
            "evidence": self.evidence,
            "metrics": self.metrics,
            "raw_ref": self.raw_ref,
            "duration_ms": self.duration_ms,
        }


    def llm_line(self) -> str:
        """Modelfile 예시와 같은 형식: 'C06 DNS: 문제, 조회 실패, DNS 서버 1.2.3.4 (수동)'"""
        return f"{self.id} {self.name}: {self.status.ko}, {self.summary}"


def error_finding(check_id: str, name: str, message: str) -> Finding:
    return Finding(check_id, name, Status.ERROR, "확인 불가", evidence=message)
