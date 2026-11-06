"""검사 모듈 공용 도우미."""
from __future__ import annotations

import re
from datetime import datetime

from . import config


def as_list(x) -> list:
    """PowerShell ConvertTo-Json은 원소가 1개인 배열을 풀어버리는 경우가 있어 항상 리스트로 맞춘다."""
    if x is None:
        return []
    if isinstance(x, list):
        return x
    return [x]


def clean_list(x) -> list:
    """None·빈 값을 뺀 목록. 와이파이가 막 끊길 때 PowerShell이 [null]을 주는 경우가 있다."""
    return [v for v in as_list(x) if v not in (None, "")]


def parse_time(s: str) -> datetime | None:
    """PowerShell .ToString('o') 형식(소수점 7자리)도 읽는다."""
    if not s:
        return None
    s = s.strip()
    m = re.match(r"^(.*?\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})?$", s)
    if not m:
        return None
    base, frac, tz = m.groups()
    frac = (frac or "")[:7]  # '.' + 최대 6자리
    tz = "+00:00" if tz == "Z" else (tz or "")
    try:
        return datetime.fromisoformat(base + frac + tz)
    except ValueError:
        return None


def ping_stats(p: dict | None) -> dict:
    """ping.ps1 결과 → 손실률·지연."""
    if not p:
        return {"sent": 0, "received": 0, "loss_pct": 100.0, "avg_ms": None, "min_ms": None, "max_ms": None}
    sent = int(p.get("sent") or 0)
    recv = int(p.get("received") or 0)
    rtts = [int(x) for x in as_list(p.get("rtts"))]
    loss = 100.0 if sent == 0 else round((sent - recv) * 100.0 / sent, 1)
    return {
        "sent": sent,
        "received": recv,
        "loss_pct": loss,
        "avg_ms": round(sum(rtts) / len(rtts)) if rtts else None,
        "min_ms": min(rtts) if rtts else None,
        "max_ms": max(rtts) if rtts else None,
        "stopped_early": bool(p.get("stopped_early")),
    }


def loss_level(loss_pct: float) -> str:
    if loss_pct <= config.LOSS_NORMAL_MAX:
        return "normal"
    if loss_pct <= config.LOSS_WARN_MAX:
        return "warning"
    return "problem"


def fmt_pct(x: float) -> str:
    return f"{x:g}%"
