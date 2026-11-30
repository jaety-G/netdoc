"""도구 게이트웨이 - 읽기 전용 검사 명령.

모든 검사 명령은 여기를 거친다.
- 카탈로그에 등록된 명령만 실행 (화이트리스트)
- 인자는 정해진 이름만, 형식 검사를 통과한 값만 허용
- 명령 문자열을 이어 붙이지 않는다: PowerShell 스크립트를 -File로 실행하고 값은 매개변수로만 넘긴다
- 실행한 모든 명령을 감사 기록(audit)에 남긴다

설정을 바꾸는 처방 명령(P01~P13)은 3단계에서 승인·백업 절차와 함께 별도로 추가한다.
"""
from __future__ import annotations

import ipaddress
import json
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

import netdoc_paths

PS_DIR = netdoc_paths.PS_DIR
IS_WINDOWS = sys.platform == "win32"


class GatewayError(Exception):
    pass


# ---------------------------------------------------------------- 인자 검사
_HOST_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def v_ipv4(x) -> str:
    try:
        return str(ipaddress.IPv4Address(str(x).strip()))
    except ValueError:
        raise GatewayError(f"IPv4 주소가 아님: {x!r}")


def v_host(x) -> str:
    s = str(x).strip().lower()
    if _HOST_RE.match(s):
        return s
    raise GatewayError(f"도메인 이름이 아님: {x!r}")


def v_target(x) -> str:
    try:
        return v_ipv4(x)
    except GatewayError:
        return v_host(x)


def v_ipport(x) -> str:
    """'1.1.1.1:53' 꼴만 (추가 검사의 포트별 연결)"""
    s = str(x).strip()
    ip, _, port = s.rpartition(":")
    if not ip or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise GatewayError(f"주소:포트가 아님: {x!r}")
    return f"{v_ipv4(ip)}:{int(port)}"


def v_https_url(x) -> str:
    s = str(x).strip()
    m = re.match(r"^https://([^/:?#]+)(/[A-Za-z0-9._~/-]*)?$", s)
    if not m:
        raise GatewayError(f"허용되지 않는 URL: {x!r}")
    v_host(m.group(1))
    return s


def v_int(lo: int, hi: int) -> Callable:
    def check(x) -> str:
        if isinstance(x, bool):
            raise GatewayError(f"정수가 아님: {x!r}")
        try:
            n = int(x)
        except (TypeError, ValueError):
            raise GatewayError(f"정수가 아님: {x!r}")
        if not lo <= n <= hi:
            raise GatewayError(f"범위 밖: {n} (허용 {lo}~{hi})")
        return str(n)
    return check


_MAC_RE = re.compile(r"^[0-9a-f]{2}([:-][0-9a-f]{2}){5}$")
_GUID_RE = re.compile(r"^\{?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\}?$")


def v_mac(x) -> str:
    s = str(x).strip().lower()
    if not _MAC_RE.match(s):
        raise GatewayError(f"BSSID(MAC 주소) 형식이 아님: {x!r}")
    return s.replace("-", ":")


def v_guid(x) -> str:
    s = str(x).strip().lower()
    if not _GUID_RE.match(s):
        raise GatewayError(f"GUID 형식이 아님: {x!r}")
    return s.strip("{}")


def v_list(item: Callable, max_items: int) -> Callable:
    """목록은 쉼표로 이어 한 값으로 넘기고 스크립트 안에서 나눈다 (-File은 배열을 받지 못함).
    각 원소가 검사를 통과해야 하므로 쉼표·공백이 섞여 들어갈 수 없다."""
    def check(xs) -> str:
        xs = [xs] if isinstance(xs, str) else list(xs)
        if not 1 <= len(xs) <= max_items:
            raise GatewayError(f"목록 개수 범위 밖: {len(xs)} (최대 {max_items})")
        return ",".join(item(x) for x in xs)
    return check


# ---------------------------------------------------------------- 카탈로그
# 작업 계획이 지켜볼 수 있는 프로그램 (프로세스 이름). 넷닥이 아는 이름만
PROCS = ("Zoom", "ms-teams", "Teams", "Discord", "CiscoCollabHost", "webexmta", "obs64", "steam", "EpicGamesLauncher")


def v_proc(x) -> str:
    if x not in PROCS:
        raise GatewayError(f"지켜볼 수 없는 프로그램: {x!r}")
    return str(x)


@dataclass(frozen=True)
class PsCommand:
    script: str
    params: dict = field(default_factory=dict)      # 이름 → 검사 함수
    required: tuple = ()
    timeout: int = 60
    kind: str = "ps"
    base: str = "checks"       # 스크립트 폴더: <base>/ps/
    write: bool = False        # 설정을 바꾸는 명령 → 사용자 승인 필수


@dataclass(frozen=True)
class ExeCommand:
    argv: tuple
    timeout: int = 20
    kind: str = "exe"


CATALOG: dict[str, PsCommand | ExeCommand] = {
    # 어댑터·IP·DNS 설정·무선 스위치 상태 (C01, C03, 다른 검사의 기준 정보)
    "context": PsCommand("context.ps1", timeout=30),
    # C02
    "wlan_interfaces": ExeCommand(("netsh", "wlan", "show", "interfaces")),
    # C04, C05
    "ping": PsCommand(
        "ping.ps1",
        {"Target": v_target, "Count": v_int(1, 100), "IntervalMs": v_int(0, 1000),
         "TimeoutMs": v_int(100, 3000), "EarlyStopAfter": v_int(1, 100)},
        required=("Target",), timeout=150,
    ),
    # C04: 기본 게이트웨이를 스크립트가 직접 찾아 ping (기준 정보 수집을 기다리지 않고 바로 시작)
    "ping_gw": PsCommand(
        "ping.ps1",
        {"AutoGateway": v_int(1, 1), "Count": v_int(1, 100), "IntervalMs": v_int(0, 1000),
         "TimeoutMs": v_int(100, 3000), "EarlyStopAfter": v_int(1, 100)},
        required=("AutoGateway",), timeout=150,
    ),
    # C06
    "dns": PsCommand("dns.ps1", {"Servers": v_list(v_ipv4, 3), "Names": v_list(v_host, 5), "Control": v_ipv4},
                     required=("Servers", "Names"), timeout=90),
    # C07
    "web": PsCommand("web.ps1", {"Urls": v_list(v_https_url, 5), "TimeoutSec": v_int(1, 15)},
                     required=("Urls",), timeout=90),
    # C08
    "settings": PsCommand("settings.ps1", timeout=60),
    # C09
    "wlanlog": PsCommand("wlanlog.ps1", {"Days": v_int(1, 7)}, timeout=60),
    # 와이파이 켜짐 여부 (11/27: '꺼짐'과 '켜져 있는데 연결 안 됨'을 구분, 켜기는 P14)
    "radio": PsCommand("radio.ps1", timeout=20),
    # C02 주변 공유기(BSSID) 목록 (P24 후보 찾기)
    "bssids": PsCommand("bssid.ps1", {"Scan": v_int(0, 1), "Guid": v_guid, "Ies": v_int(0, 1)}, timeout=30),
    # B 모드 속도 측정 (다운로드 주소는 스크립트 안에 고정: speed.cloudflare.com)
    "speed": PsCommand("speed.ps1", {"MaxMB": v_int(0, 60), "Seconds": v_int(2, 20), "Streams": v_int(1, 8),
                                     "Gateway": v_ipv4, "External": v_ipv4, "Index": v_int(0, 1_000_000)},
                       timeout=60),
    # AI 정밀 진단 추가 검사 (읽기 전용, AI는 modes/probe.py의 ID만 고른다)
    "probe_sites": PsCommand("probe_sites.ps1", {"Hosts": v_list(v_host, 8)}, required=("Hosts",), timeout=40),
    "probe_path": PsCommand("probe_path.ps1", {"Target": v_ipv4, "MaxHops": v_int(1, 10)}, required=("Target",),
                            timeout=40),
    "probe_mtu": PsCommand("probe_mtu.ps1", {"Target": v_ipv4}, required=("Target",), timeout=40),
    "probe_ports": PsCommand("probe_ports.ps1", {"Targets": v_list(v_ipport, 6)}, required=("Targets",), timeout=30),
    # C10
    # 비서 작업 계획: "줌 켜지면", "다운로드 끝날 때까지" (실행 중인 프로그램 이름, 와이파이 받은·보낸 바이트)
    "activity": PsCommand("activity.ps1", {"Names": v_list(v_proc, 8)}, timeout=20),
    "power": PsCommand("power.ps1", {"Index": v_int(0, 1_000_000)}, required=("Index",), timeout=40),
}


@dataclass
class CmdResult:
    cmd_id: str
    rc: int
    text: str
    stderr: str
    duration_ms: int
    data: dict | list | None = None


def _decode_native(b: bytes) -> str:
    """netsh 같은 콘솔 프로그램은 OEM 코드 페이지(한국어 Windows는 949)로 출력한다."""
    if b.startswith(b"\xef\xbb\xbf"):
        b = b[3:]
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if IS_WINDOWS:
        import ctypes
        cp = ctypes.windll.kernel32.GetOEMCP()
        return b.decode(f"cp{cp}", errors="replace")
    return b.decode("cp949", errors="replace")


class Gateway:
    def __init__(self, runner: Callable | None = None):
        """runner: 테스트용으로 subprocess.run 대신 쓸 함수 (argv, timeout) -> (rc, stdout_bytes, stderr_bytes)."""
        self._runner = runner
        self.audit: list[dict] = []
        self._lock = threading.Lock()

    # 명령줄 만들기 (실행 없이 검사만 - 테스트에서 사용)
    def build(self, cmd_id: str, **args) -> tuple[list[str], int]:
        spec = CATALOG.get(cmd_id)
        if spec is None:
            raise GatewayError(f"카탈로그에 없는 명령: {cmd_id!r}")
        if isinstance(spec, ExeCommand):
            if args:
                raise GatewayError(f"{cmd_id}는 인자를 받지 않음")
            return list(spec.argv), spec.timeout
        unknown = set(args) - set(spec.params)
        if unknown:
            raise GatewayError(f"{cmd_id}에 허용되지 않는 인자: {sorted(unknown)}")
        missing = [k for k in spec.required if k not in args]
        if missing:
            raise GatewayError(f"{cmd_id}에 필요한 인자 없음: {missing}")
        script = netdoc_paths.RES / spec.base / "ps" / spec.script
        argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                "-File", str(script)]
        for k in spec.params:          # 카탈로그 순서대로
            if k in args:
                argv += [f"-{k}", spec.params[k](args[k])]
        return argv, spec.timeout

    def run(self, cmd_id: str, requester: str = "rule", approved: bool = False, chosen_by: str = "",
            **args) -> CmdResult:
        """requester: 명령을 요청한 주체(rule/ai/user). 설정 변경 명령은 approved=True(사용자 승인)여야 실행."""
        started = time.perf_counter()
        spec = CATALOG.get(cmd_id)
        is_write = bool(getattr(spec, "write", False))
        entry = {"time": datetime.now().isoformat(timespec="seconds"), "cmd": cmd_id,
                 "args": {k: (list(v) if isinstance(v, (list, tuple)) else v) for k, v in args.items()},
                 "requester": requester, "kind": "write" if is_write else "read",
                 "approved": approved if is_write else None, "chosen_by": chosen_by}
        try:
            if is_write and not approved:
                raise GatewayError(f"{cmd_id}: 사용자가 승인하지 않은 설정 변경 명령")
            argv, timeout = self.build(cmd_id, **args)
            rc, out, err = self._exec(argv, timeout)
            spec = CATALOG[cmd_id]
            if spec.kind == "ps":
                text = out.decode("utf-8", errors="replace").lstrip("﻿")
                stderr = err.decode("utf-8", errors="replace")
                data = _parse_json(text, cmd_id, stderr)
            else:
                text, stderr, data = _decode_native(out), _decode_native(err), None
            res = CmdResult(cmd_id, rc, text, stderr, int((time.perf_counter() - started) * 1000), data)
            entry.update(rc=rc, ok=True, duration_ms=res.duration_ms)
            return res
        except Exception as e:
            entry.update(ok=False, error=str(e), duration_ms=int((time.perf_counter() - started) * 1000))
            raise
        finally:
            with self._lock:
                self.audit.append(entry)

    def _exec(self, argv: list[str], timeout: int) -> tuple[int, bytes, bytes]:
        if self._runner:
            return self._runner(argv, timeout)
        if not IS_WINDOWS:
            raise GatewayError("실제 검사는 Windows에서만 실행할 수 있음 (다른 OS에서는 --sim 또는 --replay 사용)")
        try:
            p = subprocess.run(argv, capture_output=True, timeout=timeout,
                               creationflags=subprocess.CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise GatewayError(f"시간 초과 ({timeout}초)")
        return p.returncode, p.stdout, p.stderr


def _parse_json(text: str, cmd_id: str, stderr: str):
    s = text.strip()
    if not s:
        raise GatewayError(f"{cmd_id}: 출력 없음. {stderr.strip()[:300]}")
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        # 혹시 경고 문구가 섞였으면 마지막 줄만 다시 시도
        last = s.splitlines()[-1]
        try:
            return json.loads(last)
        except json.JSONDecodeError:
            raise GatewayError(f"{cmd_id}: JSON 아님: {s[:300]}")
