"""처방 엔진 (설계 문서 5-2).

처방마다:  승인 확인 → 현재 설정 백업 → 적용 → 즉시 확인 검사 → 실패면 백업값으로 되돌림
전부 끝나면: 기본 검사 10개 재실행 → 전후 비교
순서는 영향이 작은 것부터. 한 처방으로 해결되면 남은 설정 변경 처방은 적용하지 않는다.
P12(방화벽)는 안내만, P13은 신고서만 만든다 (설정 변경 없음).

백엔드
- LiveBackend: 도구 게이트웨이로 실제 명령 실행 (Windows, 관리자 권한)
- SimBackend:  시뮬레이션 고장에 대한 가짜 적용 (화면·테스트용)
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

import netdoc_paths
import netdoc_cancel
from checks.diagnose import rule_diagnosis
from checks.models import Finding, Status
from checks.runner import Run, run_all
from checks.simulate import FIX, scenario
from checks.summary import overall
from gateway import Gateway


from .catalog import CATALOG, ENABLERS, applicable
from .report import build_report, captive_guide, firewall_guide

# 처방별 즉시 확인 검사와 재확인 대기(초). 대기 목록 길이만큼 다시 확인한다 (DHCP·재연결은 시간이 걸림)
VERIFY: dict[str, tuple[list[str], list[float]]] = {
    "P01": (["C06"], [1, 3]),
    "P02": (["C06", "C07"], [1]),
    "P03": (["C03", "C04"], [4, 6, 10]),
    "P04": (["C03", "C04"], [5, 8, 10]),
    "P05": (["C07", "C08"], [1, 3]),
    "P06": (["C02", "C04"], [6, 6, 10]),
    "P07": (["C01", "C02", "C04"], [8, 6, 10]),
    "P08": (["C10"], [0]),
    "P09": (["C02", "C04"], [12, 10]),
    "P10": (["C04"], [12, 10]),
    "P11": (["C07", "C08"], [1]),
    "P14": (["C02"], [6, 8, 10]),
    "P15": (["C02", "C03", "C06"], [4, 6, 8]),
    "P16": (["C03"], [5, 6, 8]),
    "P18": (["C07"], [3, 5]),
    "P19": (["C06", "C07"], [1, 3]),
    "P20": (["C05", "C08"], [1, 3]),
    "P21": (["C03"], [1]),
    "P23": (["C04", "C08"], [2, 4]),
    "P24": (["C02", "C04"], [3, 5]),     # 옮긴 직후 주소를 다시 받는 몇 초
    "P25": (["C02", "C04"], [3, 5]),
}

# 상태 등급만으로 판단하기 어려운 처방의 '나아졌다' 기준 (켜기 처방은 켜졌는지만 본다)
PREDICATE = {
    "P14": lambda a: not a["C02"].metrics.get("radio_off"),
    "P15": lambda a: not (a["C02"].metrics.get("wlansvc_stopped") or a["C03"].metrics.get("dhcp_service_stopped")
                          or a["C06"].metrics.get("dnscache_stopped")),
    "P16": lambda a: not a["C03"].metrics.get("ipv4_off"),
    "P18": lambda a: not a["C07"].metrics.get("clock_bad"),
}

SIM_DELAY = 0.4          # 시뮬레이션 명령 하나가 걸리는 척하는 시간
SIM_WAIT_SCALE = 0.15    # 시뮬레이션에서는 재확인 대기를 줄인다

STATUS_KO = {"pending": "대기", "skipped": "적용 안 함", "fixed": "해결됨", "no_effect": "효과 없음",
             "rolled_back": "되돌림", "failed": "실패", "guide": "안내", "report": "신고서", "enabled": "켜짐",
             "reboot": "재부팅 필요"}


@dataclass
class Step:
    rx: str
    name: str
    status: str = "pending"
    phase: str = ""
    message: str = ""
    chosen_by: str = ""
    backup: dict | None = None
    verify: list[dict] = field(default_factory=list)
    attempted: bool = False   # 설정 변경 명령을 실제로 보냈는가
    text: str = ""            # P12 안내문 / P13 신고서
    path: str = ""            # 신고서 저장 위치
    duration_ms: int = 0
    applied: dict | None = None   # 적용 명령이 돌려준 값 (무엇이 바뀌었는지 — 실패 원인 추적용)

    def to_dict(self) -> dict:
        return {"rx": self.rx, "name": self.name, "status": self.status, "status_ko": STATUS_KO.get(self.status, ""),
                "phase": self.phase, "message": self.message, "chosen_by": self.chosen_by,
                "has_backup": self.backup is not None, "verify": self.verify, "text": self.text, "path": self.path,
                "duration_ms": self.duration_ms, "applied": self.applied}


# ---------------------------------------------------------------- 인자 만들기
def _idx(ctx: dict) -> int | None:
    return (ctx.get("adapter") or {}).get("index")


def apply_args(rx: str, ctx: dict, f: dict[str, Finding]) -> dict:
    idx = _idx(ctx)

    def m(c):
        return f[c].metrics if c in f else {}

    if rx in ("P01", "P03", "P04", "P16", "P19", "P21"):
        return {"Index": idx}
    if rx == "P07":
        return {"Index": idx} if idx is not None else {}
    if rx == "P05":
        kinds = {i.get("kind") for i in m("C08").get("issues", [])}
        t = [x for k, x in (("proxy", "wininet"), ("winhttp_proxy", "winhttp"), ("env_proxy", "env")) if k in kinds]
        return {"Targets": t or ["wininet"]}
    if rx == "P15":
        svc = [n for n, flag in (("WlanSvc", m("C02").get("wlansvc_stopped")), ("Dhcp", m("C03").get("dhcp_service_stopped")),
                                 ("Dnscache", m("C06").get("dnscache_stopped"))) if flag]
        return {"Services": svc or ["WlanSvc"]}
    if rx == "P20":
        return {"Routes": [f"{r['dest']}_{r['next_hop']}_{r['index']}" for r in m("C08").get("bad_routes", [])]}
    if rx == "P06":
        m = f["C02"].metrics if "C02" in f else {}
        a = {"Name": (ctx.get("adapter") or {}).get("name") or "Wi-Fi"}
        prof = m.get("profile") or m.get("ssid")
        if prof:
            a["WifiProfile"] = prof
        return a
    if rx in ("P24", "P25"):
        c2 = m("C02")
        if rx == "P24":
            a = {"Bssid": (c2.get("better_bss") or {}).get("bssid"), "WifiProfile": c2.get("profile") or c2.get("ssid")}
        else:
            peer = c2.get("band_peer") or {}
            a = {"Bssid": peer.get("bssid"), "WifiProfile": peer.get("profile")}
        guid = (ctx.get("adapter") or {}).get("guid")
        return a | ({"Guid": guid} if guid else {})
    if rx == "P09":
        return {"Index": idx, "Keyword": "RoamingPreferredBandType"}
    if rx == "P10":
        return {"Index": idx, "Keyword": "MIMOPowerSaveMode"}
    if rx == "P11":
        hits = f["C08"].metrics.get("hosts_blocked", []) if "C08" in f else []
        lines = [h["line"] for h in hits if h.get("line")]
        domains = sorted({n.lower()[4:] if n.lower().startswith("www.") else n.lower()
                          for h in hits for n in h.get("names", [])})
        return {"Lines": lines, "Domains": domains}
    return {}


def restore_args(rx: str, ctx: dict, b: dict) -> dict | None:
    if not isinstance(b, dict):
        return None
    if b.get("simulated"):
        return {}
    idx = _idx(ctx)
    if rx == "P01":
        if b.get("backup_file"):
            return {"Index": idx, "BackupFile": b["backup_file"]}
        servers = [s for s in (b.get("servers") or []) if s]
        return {"Index": idx, "Servers": servers} if servers else None
    if rx == "P04":
        if not b.get("address"):
            return None
        a = {"Index": idx, "Address": b["address"], "Prefix": int(b.get("prefix") or 24)}
        if b.get("gateway"):
            a["Gateway"] = b["gateway"]
        if b.get("servers"):
            a["Servers"] = b["servers"]
        return a
    if rx in ("P05", "P11", "P15", "P20", "P23"):
        return {"BackupFile": b["backup_file"]} if b.get("backup_file") else None
    if rx == "P16":
        if b.get("enabled") is True:
            return None
        return {"Index": idx}
    if rx == "P19":
        return {"Index": idx, **({"Servers": b["servers"]} if b.get("servers") else {})}
    if rx == "P21":
        return {"Index": idx, "Mtu": int(b.get("mtu") or 1500)}
    if rx == "P08":
        return {"Ac": int(b.get("ac") or 0), "Dc": int(b.get("dc") or 0)}
    if rx in ("P09", "P10"):
        if b.get("value") is None:
            return None
        return apply_args(rx, ctx, {}) | {"Value": b["value"]}
    if rx in ("P24", "P25"):
        if not b.get("bssid") or not b.get("profile"):
            return None
        return {"Bssid": b["bssid"], "WifiProfile": b["profile"]} | ({"Guid": b["guid"]} if b.get("guid") else {})
    return {}


# ---------------------------------------------------------------- 확인 판정
def judge_verify(rx: str, before: dict[str, Finding], after: dict[str, Finding]) -> tuple[bool, str]:
    checks = [c for c in VERIFY[rx][0] if c in after]
    if rx in PREDICATE and all(c in after for c in VERIFY[rx][0]):
        if any(after[c].status == Status.ERROR for c in checks):
            return False, ", ".join(f"{c} {before[c].status.ko}→{after[c].status.ko}" for c in checks if c in before) + " (확인 검사 오류)"
        ok = bool(PREDICATE[rx](after))
        return ok, ", ".join(f"{c} {before[c].status.ko}→{after[c].status.ko}" for c in checks if c in before) + (
            "" if ok else " (아직 꺼져 있음)")
    if rx == "P07" and "C01" in before and before["C01"].status == Status.PROBLEM:
        must = ["C01"]                                  # 꺼진 어댑터를 켜는 것이 목적
    else:
        must = [c for c in checks if c in before and before[c].status in (Status.PROBLEM, Status.WARNING)]
    if rx in ("P24", "P25"):
        return _verify_p24(before, after)
    if rx == "P09" and after.get("C02") and after["C02"].status != Status.ERROR and after["C02"].metrics.get("band") not in ("2.4GHz", None):
        return True, f"대역 {before['C02'].metrics.get('band')} → {after['C02'].metrics.get('band')}"
    if not must:
        must = checks
    parts = [f"{c} {before[c].status.ko}→{after[c].status.ko}" for c in must if c in before]
    errored = [c for c in must if c in after and after[c].status == Status.ERROR]
    improved = (
        bool(must)
        and not errored
        and all(
            (after[c].status.rank < before[c].status.rank)
            if before[c].status != Status.ERROR
            else (after[c].status == Status.NORMAL)
            for c in must if c in before
        )
    )
    if errored:
        parts.append(f"{', '.join(errored)} 확인 불가")
    worse = [c for c in checks if c in before and after[c].status == Status.PROBLEM
             and before[c].status != Status.PROBLEM]
    if worse:
        parts.append(f"{', '.join(worse)} 나빠짐")
    return improved and not worse, ", ".join(parts)


def _verify_p24(before: dict[str, Finding], after: dict[str, Finding]) -> tuple[bool, str]:
    """다른 공유기로 옮겨졌고, 신호가 10 이상 오르거나 2.4GHz → 5·6GHz가 됐고, 공유기 ping이 나빠지지 않았는가."""
    if "C02" in after and after["C02"].status == Status.ERROR:
        return False, "옮긴 뒤 와이파이 상태 확인 불가"
    b2, a2 = before["C02"].metrics, after["C02"].metrics if "C02" in after else {}
    if not a2.get("connected"):
        return False, "옮긴 뒤 와이파이 연결 안 됨"
    sb, sa = b2.get("signal"), a2.get("signal")
    moved = (a2.get("bssid") or "").lower() != (b2.get("bssid") or "").lower()
    up = sb is not None and sa is not None and sa - sb >= 10
    band_up = b2.get("band") == "2.4GHz" and a2.get("band") in ("5GHz", "6GHz")
    msg = (f"공유기 {b2.get('bssid')} → {a2.get('bssid')}, 신호 {sb}% → {sa}%, "
           f"{b2.get('band')} → {a2.get('band')}")
    if b2.get("ssid") != a2.get("ssid"):
        msg = f"와이파이 {b2.get('ssid')} → {a2.get('ssid')}, " + msg
    c4_err = "C04" in after and after["C04"].status == Status.ERROR and ("C04" not in before or before["C04"].status != Status.ERROR)
    worse = c4_err or ("C04" in before and "C04" in after and after["C04"].status != Status.ERROR
                       and after["C04"].status.rank > before["C04"].status.rank)
    if worse:
        msg += f", C04 {before['C04'].status.ko}→{after['C04'].status.ko} 나빠짐"
    return moved and (up or band_up) and not worse, msg


# ---------------------------------------------------------------- 백엔드
class LiveBackend:
    wait_scale = 1.0

    def __init__(self, ctx: dict, gateway: Gateway | None = None):
        self.ctx = ctx
        self.gw = gateway or Gateway()
        self.is_admin = bool(ctx.get("is_admin"))

    def call(self, rx: str, action: str, args: dict, chosen_by: str) -> dict:
        cmd = "rx_adv" if rx in ("P09", "P10") else f"rx_{rx}"   # P25는 rx_P25 (스크립트는 P24와 같음)
        res = self.gw.run(cmd, requester="user", approved=True, chosen_by=chosen_by, Action=action, **args)
        return res.data or {"ok": False, "error": "출력 없음"}

    def verify(self, checks: list[str]) -> dict[str, Finding]:
        run = run_all(only=checks, save=False, gateway=self.gw)
        if run.context.get("adapter"):
            self.ctx = run.context        # IP 갱신 후 바뀐 값 반영
        return {f.id: f for f in run.findings}

    def recheck(self, progress: Callable | None) -> Run:
        return run_all(gateway=Gateway(), progress=progress)

    @property
    def audit(self) -> list[dict]:
        return self.gw.audit


class SimBackend:
    """시뮬레이션: FIX 처방을 적용하면 정상(F10)이 되고, 다른 처방은 효과가 없다."""

    def __init__(self, sim: str, delay: float | None = None):
        self.sim = sim.upper()
        self.ctx, _ = scenario(self.sim)
        self.is_admin = True
        self.fixed = False
        self.delay = SIM_DELAY if delay is None else delay
        self.wait_scale = SIM_WAIT_SCALE if self.delay else 0.0
        self.audit: list[dict] = []

    def call(self, rx: str, action: str, args: dict, chosen_by: str) -> dict:
        time.sleep(self.delay)
        self.audit.append({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "cmd": f"rx_{rx}(sim)",
                           "args": {"Action": action, **{k: v for k, v in args.items()}}, "requester": "user",
                           "kind": "write", "approved": True, "chosen_by": chosen_by, "ok": True, "rc": 0,
                           "duration_ms": int(self.delay * 1000)})
        if action == "backup":
            return {"ok": True, "data": {"simulated": True, "rx": rx}}
        if action == "apply" and FIX.get(self.sim) == rx:
            self.fixed = True
        if action == "restore":
            self.fixed = False
        return {"ok": True, "data": None}

    def verify(self, checks: list[str]) -> dict[str, Finding]:
        run = run_all(sim="F10" if self.fixed else self.sim, only=checks, save=False)
        return {f.id: f for f in run.findings}

    def recheck(self, progress: Callable | None) -> Run:
        def slow(f):
            time.sleep(self.delay / 2)
            if progress:
                progress(f)
        return run_all(sim="F10" if self.fixed else self.sim, progress=slow)


# ---------------------------------------------------------------- 실행
def compare(before: list[Finding], after: list[Finding]) -> dict:
    b = {f.id: f for f in before}
    # 시계가 틀린 채로 읽은 끊김 기록은 '최근 3일' 범위가 어긋나 비교할 수 없다 (실제 검증 F16)
    c07 = b.get("C07")
    clock_was_bad = bool(c07 and (c07.metrics or {}).get("clock_bad"))
    rows = []
    for f in after:
        o = b.get(f.id)
        if o is None:
            continue
        if f.status == Status.ERROR or o.status == Status.ERROR or (f.id == "C09" and clock_was_bad):
            change = "unknown"
        elif f.status.rank < o.status.rank:
            change = "better"
        elif f.status.rank > o.status.rank:
            change = "worse"
        else:
            change = "same"
        rows.append({"id": f.id, "name": f.name, "before": o.status.value, "after": f.status.value,
                     "before_summary": o.summary, "after_summary": f.summary, "change": change})
    bd, ad = rule_diagnosis(before), rule_diagnosis(after)
    return {"rows": rows, "before": {"status": bd["status"], "title": bd["title"]},
            "after": {"status": ad["status"], "title": ad["title"], "diagnosis": ad},
            "better": sum(r["change"] == "better" for r in rows), "worse": sum(r["change"] == "worse" for r in rows),
            "resolved": ad["status"] == "정상" or (bd["root_cause_check"] != ad["root_cause_check"]
                                                  and ad["status"] != "문제")}


def execute(rx_ids: list[str], *, run_id: str, findings: list[Finding], final: dict, backend,
            emit: Callable[[str, dict], None], store=None, chosen_by: dict | None = None,
            version: str = "") -> dict:
    # 진단이 정한 순서(영향이 작은 것부터)를 지키고, 설정을 바꾸지 않는 안내·신고서는 맨 뒤로
    plan = sorted(dict.fromkeys(rx_ids), key=lambda r: CATALOG[r].kind != "change")
    steps = [Step(r, CATALOG[r].name, chosen_by=(chosen_by or {}).get(r, "")) for r in plan]
    emit("apply_start", {"steps": [s.to_dict() for s in steps]})
    current = {f.id: f for f in findings}
    resolved_by = ""

    def push(s: Step):
        emit("rx", s.to_dict())

    for s in steps:
        t0 = time.perf_counter()
        spec = CATALOG[s.rx]
        try:
            if spec.kind == "guide" and s.rx == "P17":
                s.status, s.text = "guide", captive_guide(current)
                s.message = "와이파이 로그인 페이지에서 로그인한 뒤 다시 진단하세요"
            elif spec.kind == "guide":
                s.status, s.text = "guide", firewall_guide(current)
                s.message = "방화벽 규칙은 직접 확인하도록 안내합니다"
            elif spec.kind == "report":
                s.text = build_report(run_id, list(current.values()), final, version)
                d = netdoc_paths.DATA / "reports"
                d.mkdir(parents=True, exist_ok=True)
                p = d / f"신고서_{run_id}.txt"
                p.write_text(s.text, encoding="utf-8-sig")
                s.status, s.path, s.message = "report", str(p), "신고서를 만들었습니다"
            elif resolved_by:
                s.status, s.message = "skipped", f"{resolved_by}로 해결되어 적용하지 않음"
            elif netdoc_cancel.requested():
                s.status, s.message = "skipped", "취소해서 하지 않음"
            else:
                ok, why = applicable(s.rx, current)
                if not ok:
                    s.status, s.message = "skipped", why
                elif spec.admin and not backend.is_admin:
                    s.status, s.message = "failed", "관리자 권한이 필요합니다. 넷닥을 관리자 권한으로 다시 실행하세요"
                else:
                    _run_change(s, spec, backend, current, push)
                    if s.status == "fixed" and s.rx in ENABLERS:
                        s.status = "enabled"          # 켜졌음: 다음 처방(예: 재연결)으로 이어서 확인
                    elif s.status == "fixed":
                        resolved_by = s.rx
        except Exception as e:  # 한 처방의 오류가 전체를 멈추지 않게
            s.status, s.message = "failed", f"{type(e).__name__}: {e}"
        s.phase = "done"
        s.duration_ms = int((time.perf_counter() - t0) * 1000)
        push(s)
        if store:
            store.save_action(run_id, s.rx, approved=True, backup=s.backup, result=s.to_dict(),
                              rolled_back=s.status == "rolled_back")

    if not any(s.attempted for s in steps):
        # 안내·신고서뿐이라 설정이 바뀌지 않았음 → 다시 진단할 필요 없음
        after = Run(run_id=run_id, mode="same", started_at="", findings=findings)
        cmp = compare(findings, findings) | {"after_run_id": run_id, "before_run_id": run_id, "rechecked": False}
        if store:
            store.save_audit(run_id, backend.audit)
        return {"steps": [s.to_dict() for s in steps], "compare": cmp, "after_run": after}

    emit("recheck_start", {})
    after = backend.recheck(lambda f: emit("check", f.to_dict()))
    cmp = compare(findings, after.findings) | {"after_run_id": after.run_id, "before_run_id": run_id,
                                               "rechecked": True}
    if store:
        store.save_run(after, overall(after.findings).value)
        store.save_diagnosis(after.run_id, "final", result=cmp["after"]["diagnosis"] | {"rule": cmp["after"]["diagnosis"],
                                                                                       "ai": None}, rule_only=True)
        store.save_comparison(run_id, after.run_id, cmp)
        store.save_audit(run_id, backend.audit)
    return {"steps": [s.to_dict() for s in steps], "compare": cmp, "after_run": after}


def _run_change(s: Step, spec, backend, current: dict[str, Finding], push) -> None:
    ctx = backend.ctx
    args = apply_args(s.rx, ctx, current)
    if spec.kind == "reset":
        s.phase, s.attempted = "apply", True
        push(s)
        r = backend.call(s.rx, "apply", args, s.chosen_by)
        s.status = "reboot" if r.get("ok") else "failed"
        s.message = "초기화했습니다. PC를 다시 시작해야 적용됩니다 (되돌릴 수 없음)" if r.get("ok") else f"실패: {r.get('error')}"
        return
    if spec.backup:
        s.phase = "backup"
        push(s)
        b = backend.call(s.rx, "backup", args, s.chosen_by)
        if not b.get("ok"):
            s.status, s.message = "failed", f"백업 실패라 적용하지 않음: {b.get('error')}"
            return
        s.backup = b.get("data") or {}

    s.phase = "apply"
    s.attempted = True
    push(s)
    r = backend.call(s.rx, "apply", args, s.chosen_by)
    s.applied = r.get("data") if isinstance(r.get("data"), dict) else None
    if not r.get("ok"):
        s.message = f"적용 실패: {r.get('error')}"
        _rollback(s, backend, ctx)
        if s.status != "rolled_back":
            s.status = "failed"
        return

    s.phase = "verify"
    push(s)
    checks, waits = VERIFY[s.rx]
    ok, msg = False, ""
    for w in waits:
        time.sleep(w * getattr(backend, "wait_scale", 1.0))
        after = backend.verify(checks)
        ok, msg = judge_verify(s.rx, current, after)
        s.verify.append({"after": {c: after[c].status.value for c in after}, "ok": ok, "message": msg})
        if ok:
            break
    if ok:
        current.update(after)
        s.status, s.message = "fixed", f"확인 검사 통과: {msg}"
        return
    if s.backup is not None:
        s.message = f"확인 검사에서 효과가 없어 원래대로 되돌림 ({msg})"
        _rollback(s, backend, ctx)
        if s.status != "rolled_back":
            s.status = "failed"
    else:
        current.update(after)
        s.status, s.message = "no_effect", f"효과 없음 ({msg})"


def _rollback(s: Step, backend, ctx: dict) -> None:
    if s.backup is None:
        return
    if s.rx == "P16" and isinstance(s.backup, dict) and s.backup.get("enabled") is True and not s.backup.get("simulated"):
        s.status = "rolled_back"        # 원래 IPv4가 켜져 있었으면 끄지 않고 그대로 둠
        return
    s.phase = "restore"
    rargs = restore_args(s.rx, ctx, s.backup)
    if rargs is None:
        s.message += f" / 되돌리기 생략: 복원할 백업값이 없음 (백업값: {s.backup})"
        return
    try:
        r = backend.call(s.rx, "restore", rargs, s.chosen_by)
    except Exception as e:
        s.message += f" / 되돌리기 실패: {type(e).__name__}: {e} (백업값: {s.backup})"
        return
    if r.get("ok"):
        s.status = "rolled_back"
    else:
        s.message += f" / 되돌리기 실패: {r.get('error')} (백업값: {s.backup})"


def chosen_by_map(final: dict) -> dict:
    ai_rx = (set(final.get("prescriptions") or []) if final.get("prescriptions_source") == "ai" else set()) | set(
        final.get("ai_prescriptions") or [])
    rule_rx = set((final.get("rule") or {}).get("prescriptions") or [])
    return {r: ("ai" if r in ai_rx else "rule") for r in ai_rx | rule_rx}

