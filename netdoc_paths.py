"""파일 위치 한곳 관리.

- RES:  읽기 전용 자원 (PowerShell 스크립트, 화면, 스키마). 개발 중엔 프로젝트 폴더,
        NetDoc.exe로 묶이면 실행 때 풀리는 임시 폴더(sys._MEIPASS).
- DATA: 쓰는 기록 (runs/, netdoc.db). 개발 중엔 프로젝트 폴더,
        exe에서는 exe 옆 NetDoc_data 폴더 (쓸 수 없으면 %LOCALAPPDATA%\\NetDoc).
        환경 변수 NETDOC_DATA로 바꿀 수 있다.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
RES = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def _writable(d: Path) -> bool:
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _data_dir() -> Path:
    env = os.environ.get("NETDOC_DATA")
    if env:
        return Path(env)
    if not FROZEN:
        return RES
    beside = Path(sys.executable).resolve().parent / "NetDoc_data"
    if _writable(beside):
        return beside
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "NetDoc"


# NetDoc.exe --sim (환경 변수 NETDOC_SIM=1): Windows에서도 가상 캠퍼스로만 동작, PC 와이파이를 건드리지 않음
SIM = os.environ.get("NETDOC_SIM") == "1"
LIVE = sys.platform == "win32" and not SIM

DATA = _data_dir()
RUNS_DIR = DATA / "runs"
_DB = "netdoc_sim.db" if SIM else "netdoc.db"     # 가상 캠퍼스 기록이 실제 강의실·공유기 기록에 섞이지 않게
DB_PATH = DATA / _DB if (FROZEN or os.environ.get("NETDOC_DATA")) else DATA / "storage" / _DB

PS_DIR = RES / "checks" / "ps"
WEB_DIR = RES / "web"
AI_DIR = RES / "ai"
