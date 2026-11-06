"""검사 결과를 LLM 입력 텍스트·터미널 표로 바꾼다."""
from __future__ import annotations

from .models import Finding, Status

_ICON = {Status.NORMAL: "  ", Status.WARNING: "! ", Status.PROBLEM: "X ", Status.ERROR: "? "}


def llm_text(findings: list[Finding], include_normal: bool = True) -> str:
    """netdoc 모델 입력. 검사 오류(확인 불가)는 넣지 않는다 - 사실만 근거로 쓰게 하려고."""
    lines = []
    for f in findings:
        if f.status == Status.ERROR:
            continue
        if not include_normal and f.status == Status.NORMAL:
            continue
        lines.append(f.llm_line())
    return "\n".join(lines)


def overall(findings: list[Finding]) -> Status:
    ranked = [f.status for f in findings if f.status != Status.ERROR]
    return max(ranked, key=lambda s: s.rank) if ranked else Status.ERROR


def table(findings: list[Finding]) -> str:
    out = []
    for f in findings:
        out.append(f"{_ICON[f.status]}{f.id} {f.name:<14} {f.status.ko:<3} {f.summary}"
                   + (f"  [{f.duration_ms / 1000:.1f}s]" if f.duration_ms else ""))
    return "\n".join(out)
