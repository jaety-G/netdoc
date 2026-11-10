"""넷닥 실제 고장 검증 (설계 문서 9장).

고장마다 PC 안에서 혼자 끝까지 실행한다 (고장 중에는 인터넷이 끊길 수 있으므로 외부 도움 없이):
  고장 만들기 → 기본 검사 10개 → 규칙 진단 + AI 진단 → 처방 적용(백업·확인·되돌림) → 재진단 → 고장 되돌리기
고장 되돌리기는 오류가 나도 항상 실행한다 (finally).

  python eval\\run_eval.py                       기본 순서 F10 F01 F03 F04 F06 F08 F02 F05, 각 1회
  python eval\\run_eval.py --faults F01 F04 --repeat 4
  python eval\\run_eval.py --no-apply            진단만
  python eval\\run_eval.py --dry-sim             시뮬레이션으로 이 스크립트 자체를 점검 (어느 OS에서나)

결과: eval/results/eval_<시각>/  results.json, summary.md, progress.log, data/(진단 원자료·신고서)
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "eval" / "results" / datetime.now().strftime("eval_%Y%m%d_%H%M%S")
os.environ.setdefault("NETDOC_DATA", str(OUT / "data"))

from ai.netdoc import OllamaClient, diagnose  # noqa: E402
from checks.diagnose import rule_diagnosis  # noqa: E402
from checks.models import Status  # noqa: E402
from checks.runner import run_all  # noqa: E402
from checks.summary import overall  # noqa: E402
from gateway import Gateway  # noqa: E402
from prescriptions import engine  # noqa: E402
from server.orchestrator import merge  # noqa: E402

FAULT_PS = ROOT / "eval" / "faults" / "fault.ps1"
# 기대 결과: 뿌리 원인 검사, 실제로 고치는 처방 (설계 문서 9-1)
EXPECT = {
    "F01": ("C06", "P01", "DNS 1.2.3.4"),
    "F02": ("C03", "P04", "잘못된 게이트웨이(수동 IP)"),
    "F03": ("C08", "P05", "없는 프록시"),
    "F04": ("C08", "P11", "hosts naver.com 고정"),
    "F05": ("C01", "P07", "어댑터 꺼짐"),
    "F06": ("C08", "P12", "방화벽 브라우저 차단"),
    "F07": ("C04", "P09", "2.4GHz 무선 손실"),
    "F08": ("C10", "P08", "와이파이 최대 절전"),
    "F09": ("C05", "P13", "상위 구간 (핫스팟)"),
    "F10": ("", "", "정상"),
    "F11": ("C02", "P14", "비행기 모드·와이파이 끔"),
    "F12": ("C02", "P15", "WLAN 서비스 꺼짐"),
    "F13": ("C03", "P15", "DHCP 클라이언트 서비스 꺼짐"),
    "F14": ("C03", "P16", "어댑터 속성에서 IPv4 끔"),
    "F15": ("C01", "P07", "장치 관리자에서 와이파이 끔"),
    "F16": ("C07", "P18", "PC 시계 400일 빠름"),
    "F18": ("C08", "P05", "WinHTTP 프록시"),
    "F19": ("C08", "P20", "수동 경로가 인터넷 가로챔"),
    "F20": ("C03", "P21", "MTU 1280"),
    "F21": ("C02", "P06", "자동 연결 끄고 연결 끊기"),
    "F22": ("C08", "P23", "방화벽 기본 차단"),
    "F23": ("C08", "P05", "환경 변수 프록시"),
    "F24": ("C06", "P01", "설정 앱에서 이 와이파이만 DNS 수동 192.193.194.195"),
    "F25": ("C02", "P24", "같은 이름의 약한 공유기에 붙음 (더 센 공유기가 근처에)"),
    "F26": ("C04", "P25", "같은 공유기의 2.4GHz 와이파이(다른 이름)에 붙음"),
    # 규칙의 함정: 웹·DNS는 되는데 ping만 막힘 → 규칙은 '공유기와 통신 안 됨'(P06·P07), 정답은 방화벽 규칙 안내
    "F27": ("C08", "P12", "방화벽이 나가는 ping만 차단 (웹은 됨)"),
    # AI 정밀 진단이 필요한 사례: 규칙만은 C07 '원인 미확인'(P02·P22)
    "F28": ("C08", "P12", "방화벽이 구글 주소 대역만 차단"),
}
SETTLE_SEC = {"F02": 6, "F05": 6, "F03": 2, "F01": 2, "F11": 5, "F12": 5, "F14": 6, "F15": 8, "F21": 5, "F16": 2, "F24": 3, "F25": 5, "F26": 6, "F27": 2, "F28": 2}
# 연결을 끊는 고장은 뒤로
DEFAULT_ORDER = ["F10", "F25", "F26", "F01", "F24", "F03", "F04", "F06", "F08", "F18", "F23", "F20", "F13", "F16", "F14", "F19", "F22",
                 "F02", "F12", "F11", "F21", "F15", "F05"]

LOG_PATH = OUT / "progress.log"


_last_log = [0.0]
SLEEP_GAP_SEC = 600   # 기록 사이가 10분 넘게 비면 PC가 잠들었던 것으로 본다 (실제 검증 13:34~15:06, 15:37~16:17)


def log(msg: str) -> None:
    now = time.monotonic()   # 벽시계가 아님: 시계 고장(F16)으로 시간이 뛰어도 오탐하지 않게
    if _last_log[0] and now - _last_log[0] > SLEEP_GAP_SEC:
        gap = f"{datetime.now():%H:%M:%S} [!] {int((now - _last_log[0]) // 60)}분 동안 기록 없음: PC가 잠들었을 수 있음 (이 고장 결과는 믿기 어려움)"
        print(gap, flush=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(gap + "\n")
    _last_log[0] = now
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def ps_fault(fid: str, do: str, dry: bool, *extra: str) -> tuple[int, str]:
    if dry:
        return 0, f"(dry) {fid} {do}"
    p = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", str(FAULT_PS), "-Id", fid, "-Do", do, *extra],
                       capture_output=True, timeout=180, creationflags=subprocess.CREATE_NO_WINDOW)
    out = (p.stdout + p.stderr).decode("utf-8", errors="replace").strip()
    if not out:
        out = (p.stdout + p.stderr).decode("cp949", errors="replace").strip()
    return p.returncode, out[-800:]


def fault_status(dry: bool) -> str:
    if dry:
        return "No faults are made."
    p = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", str(FAULT_PS), "-Do", "status"], capture_output=True, timeout=60,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    return (p.stdout + p.stderr).decode("utf-8", errors="replace").strip()


RECOVERY_CHECKS = ["C01", "C02", "C03", "C04", "C06"]
BASELINE: dict[str, str] = {}      # 검증 시작 전 이 PC의 상태 (복구 판단 기준)
BASELINE_WIFI: dict[str, str] = {}  # 검증 시작 전 연결돼 있던 와이파이 (복구가 안 될 때 다시 연결)
SKIP_RC = 3                         # fault.ps1: 이 PC에서는 만들 수 없는 고장


def wait_network(dry: bool, timeout: int = 120) -> dict:
    """고장을 되돌린 뒤 검증 시작 전 상태(BASELINE)만큼 돌아올 때까지 기다린다.
    원래 망이 불안정하면(예: DNS 실패) 그 상태까지만 돌아오면 복구로 본다."""
    if dry:
        return {"ok": True, "sec": 0}
    rank = {s.value: s.rank for s in Status}
    t0 = time.time()
    last = {}
    while time.time() - t0 < timeout:
        r = run_all(only=RECOVERY_CHECKS, save=False, gateway=Gateway())
        last = {f.id: f.status.value for f in r.findings}
        if all(rank.get(last.get(c), 9) <= rank.get(BASELINE.get(c, "normal"), 0) and last.get(c) != "error"
               for c in RECOVERY_CHECKS):
            return {"ok": True, "sec": round(time.time() - t0), "state": last}
        time.sleep(5)
    return {"ok": False, "sec": round(time.time() - t0), "state": last}


def is_admin() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def one(fid: str, rnd: int, a, llm) -> dict:
    exp_root, exp_fix, desc = EXPECT[fid]
    rec = {"fault": fid, "round": rnd, "desc": desc, "expected_root": exp_root, "expected_fix": exp_fix,
           "started": datetime.now().isoformat(timespec="seconds")}
    made = False
    try:
        if fid != "F10":
            rc, txt = ps_fault(fid, "make", a.dry_sim)
            rec["make"] = {"rc": rc, "out": txt}
            log(f"[{fid}] 고장 만들기 rc={rc} {txt.splitlines()[-1] if txt else ''}")
            if rc == SKIP_RC:
                rec["skipped"] = txt.splitlines()[-1] if txt else "이 PC에서 만들 수 없음"
                rec["recovery"] = {"ok": True, "sec": 0}
                log(f"[{fid}] 건너뜀: 이 PC에서는 이 고장을 만들 수 없음")
                return rec
            made = True
            if rc != 0:
                raise RuntimeError(f"고장 만들기 실패: {txt}")
            time.sleep(0 if a.dry_sim else SETTLE_SEC.get(fid, 2))

        t0 = time.perf_counter()
        run = run_all(sim=fid if a.dry_sim else None, gateway=None if a.dry_sim else Gateway())
        rec["checks_ms"] = int((time.perf_counter() - t0) * 1000)
        rec["findings"] = {f.id: {"status": f.status.value, "summary": f.summary} for f in run.findings}
        rec["run_id"] = run.run_id
        log(f"[{fid}] 검사 {rec['checks_ms'] / 1000:.1f}초: "
            + " ".join(f"{f.id}={f.status.ko}" for f in run.findings if f.status != Status.NORMAL))

        rule = rule_diagnosis(run.findings)
        rec["rule"] = {k: rule[k] for k in ("status", "title", "root_cause_check", "prescriptions", "consequences")}
        ai = None
        if not a.no_ai and overall(run.findings) != Status.NORMAL:
            ai = diagnose(run.findings, llm)
            rec["ai"] = {"ok": ai["ok"], "duration_ms": ai.get("duration_ms"), "attempts": ai.get("attempts"),
                         "error": ai.get("error", ""), "warnings": ai.get("warnings", []),
                         "stats": ai.get("stats", {}), "raw": ai.get("raw", "")[:1500]}
            if ai["ok"]:
                r = ai["result"]
                rec["ai"].update({k: r[k] for k in ("status", "title", "root_cause_check", "prescriptions",
                                                    "consequences", "cause", "explain", "fixable")})
            log(f"[{fid}] AI {'성공' if ai['ok'] else '실패'} {ai.get('duration_ms', 0) / 1000:.0f}초: "
                + (f"{ai['result']['root_cause_check']} {ai['result']['prescriptions']} {ai['result']['title']}"
                   if ai["ok"] else ai.get("error", "")))
        final = merge(rule, ai)
        rec["final_rx"] = final["prescriptions"]
        rec["diag_ms"] = rec["checks_ms"] + (rec.get("ai", {}).get("duration_ms") or 0)

        def ok_root(x):
            return x is not None and x == exp_root

        rec["score"] = {
            "rule_root": ok_root(rule["root_cause_check"]),
            "rule_rx": (exp_fix in rule["prescriptions"]) if exp_fix else not rule["prescriptions"],
            "ai_root": ok_root(rec["ai"].get("root_cause_check")) if rec.get("ai", {}).get("ok") else None,
            "ai_rx": ((exp_fix in rec["ai"]["prescriptions"]) if exp_fix else not rec["ai"]["prescriptions"])
            if rec.get("ai", {}).get("ok") else None,
            "false_alarm": fid == "F10" and rule["status"] == "문제",
        }
        log(f"[{fid}] 규칙: {rule['root_cause_check'] or '-'} {rule['prescriptions']} {rule['title']}  "
            f"정답 원인={rec['score']['rule_root']} 처방={rec['score']['rule_rx']}")

        if not a.no_apply and final["prescriptions"]:
            backend = engine.SimBackend(fid, delay=0) if a.dry_sim else engine.LiveBackend(run.context)
            t1 = time.perf_counter()

            def emit(kind, data):
                if kind == "rx" and data.get("phase") == "done":
                    log(f"[{fid}]   {data['rx']} {data['status_ko']}: {data['message'][:120]}")
                elif kind == "recheck_start":
                    log(f"[{fid}]   재진단 시작")

            out = engine.execute(final["prescriptions"], run_id=run.run_id, findings=run.findings, final=final,
                                 backend=backend, emit=emit, chosen_by=engine.chosen_by_map(final))
            rec["apply_ms"] = int((time.perf_counter() - t1) * 1000)
            rec["steps"] = [{k: s[k] for k in ("rx", "status", "message", "duration_ms", "verify", "applied") if k in s} for s in out["steps"]]
            c = out["compare"]
            rec["after"] = {"title": c["after"]["title"], "status": c["after"]["status"], "resolved": c["resolved"],
                            "rechecked": c.get("rechecked"), "better": c["better"], "worse": c["worse"],
                            "rows": [r for r in c["rows"] if r["change"] != "same"]}
            rec["audit_writes"] = [x for x in backend.audit if x.get("kind") == "write"]
            log(f"[{fid}] 처방 후: {c['after']['title']} (해결={c['resolved']}, 나아짐 {c['better']}, "
                f"나빠짐 {c['worse']}) {rec['apply_ms'] / 1000:.0f}초")
    except Exception as e:
        rec["error"] = f"{type(e).__name__}: {e}"
        rec["trace"] = traceback.format_exc()[-2000:]
        log(f"[{fid}] 오류: {rec['error']}")
    finally:
        if made:
            rc, txt = ps_fault(fid, "undo", a.dry_sim)
            rec["undo"] = {"rc": rc, "out": txt}
            log(f"[{fid}] 고장 되돌리기 rc={rc}")
        if "recovery" not in rec:
            rec["recovery"] = wait_network(a.dry_sim)
            if not rec["recovery"]["ok"]:
                # 되돌려도 안 돌아오면 다음 고장이 오염되지 않게 기본 상태로 복구한다 (서비스·어댑터·무선·재연결)
                log(f"[{fid}] 네트워크가 안 돌아와 기본 복구 실행")
                prof = BASELINE_WIFI.get("profile") or BASELINE_WIFI.get("ssid") or ""
                rc, txt = ps_fault("F10", "heal", a.dry_sim, *(["-WifiProfile", prof] if prof else []))
                rec["heal"] = {"rc": rc, "out": txt}
                rec["recovery"] = wait_network(a.dry_sim)
                rec["recovery"]["healed"] = True
            log(f"[{fid}] 네트워크 복구 {'확인' if rec['recovery']['ok'] else '안 됨'} ({rec['recovery']['sec']}초"
                f"{', 기본 복구 후' if rec['recovery'].get('healed') else ''})")
    return rec


def summary_md(recs: list[dict], meta: dict) -> str:
    def mark(v):
        return "-" if v is None else ("O" if v else "X")

    lines = [f"# 넷닥 실제 고장 검증 {meta['started']}", "",
             f"PC: Windows {meta.get('os', '')}, AI: {meta['ai']}, 처방 적용: {'예' if meta['apply'] else '아니오'}", "",
             "시작 전 상태: " + (", ".join(f"{k} {v['status']}" for k, v in meta.get("baseline", {}).items()
                                     if v["status"] != "normal") or "모두 정상"), "",
             "| 고장 | 기대 | 규칙 원인 | AI 원인 | 규칙 처방 | AI 처방 | 적용 결과 | 처방 후 | 진단 시간 | 복구 |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in recs:
        if r.get("skipped"):
            lines.append(f"| {r['fault']} {r['desc']} | | 건너뜀: 이 PC에서 만들 수 없음 | | | | | | | - |")
            continue
        if r.get("error") and "rule" not in r:
            lines.append(f"| {r['fault']} {r['desc']} | | 오류: {r['error'][:60]} | | | | | | | "
                         f"{'O' if r['recovery']['ok'] else 'X'} |")
            continue
        s = r.get("score", {})
        ai = r.get("ai", {})
        steps = ", ".join(f"{x['rx']} {engine.STATUS_KO.get(x['status'], x['status'])}" for x in r.get("steps", []))
        lines.append(
            f"| {r['fault']} {r['desc']} | {r['expected_root'] or '없음'} {r['expected_fix']} "
            f"| {r['rule']['root_cause_check'] or '-'} {mark(s.get('rule_root'))} "
            f"| {(ai.get('root_cause_check') or '-') if ai.get('ok') else ('실패' if ai else '생략')} {mark(s.get('ai_root'))} "
            f"| {' '.join(r['rule']['prescriptions']) or '-'} {mark(s.get('rule_rx'))} "
            f"| {' '.join(ai.get('prescriptions', [])) if ai.get('ok') else '-'} {mark(s.get('ai_rx'))} "
            f"| {steps or '-'} | {r.get('after', {}).get('title', '-')} "
            f"| {r.get('diag_ms', 0) / 1000:.0f}초 | {'O' if r['recovery']['ok'] else 'X'} {r['recovery']['sec']}초 |")
    n = [r for r in recs if "score" in r]
    if n:
        def rate(key):
            vals = [r["score"][key] for r in n if r["score"].get(key) is not None]
            return f"{sum(vals)}/{len(vals)}" if vals else "-"
        lines += ["", f"- 원인 정확도: 규칙 {rate('rule_root')}, AI {rate('ai_root')}",
                  f"- 처방 정확도: 규칙 {rate('rule_rx')}, AI {rate('ai_rx')}",
                  f"- 수리 성공: {sum(1 for r in n if r.get('after', {}).get('resolved'))}/"
                  f"{sum(1 for r in n if r['expected_fix'] and r['expected_fix'] not in ('P12', 'P13'))} "
                  "(설정으로 고치는 고장 기준)",
                  f"- 오탐(F10에서 '문제'): {sum(1 for r in n if r['score'].get('false_alarm'))}"]
    errs = [r for r in recs if r.get("error")]
    if errs:
        lines += ["", "## 오류", *[f"- {r['fault']}: {r['error']}" for r in errs]]
    return "\n".join(lines) + "\n"


def keep_awake(on: bool) -> None:
    """검증 중 Windows가 절전으로 들어가지 않게 한다 (설정은 바꾸지 않고, 이 프로그램이 도는 동안만).
    덮개를 닫거나 직접 절전을 누르면 막지 못한다."""
    if sys.platform != "win32":
        return
    import ctypes
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--faults", nargs="+", default=DEFAULT_ORDER)
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--no-ai", action="store_true")
    ap.add_argument("--no-apply", action="store_true")
    ap.add_argument("--dry-sim", action="store_true", help="실제 PC를 건드리지 않고 시뮬레이션으로 스크립트 점검")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    if not a.dry_sim:
        if sys.platform != "win32" or not is_admin():
            log("관리자 권한 Windows에서 실행해야 합니다 (eval\\run_eval.bat)")
            return 1
        keep_awake(True)
        log("검증하는 동안 PC가 절전으로 들어가지 않게 했습니다 (덮개를 닫으면 막지 못함)")
        st = fault_status(False)
        if "Made" in st:
            log(f"이미 만들어진 고장이 있어 중단합니다. 먼저 되돌리세요: {st}")
            return 1

    llm = OllamaClient()
    av = llm.available()
    ai_state = "끔" if a.no_ai else ("사용" if av["running"] and av["model"] else f"없음 ({av['error'][:80]})")
    if a.dry_sim and not a.no_ai:
        from tests.fakes import FakeLLM
        llm, ai_state = FakeLLM(), "가짜(점검용)"
    elif ai_state == "사용":
        try:
            log(f"AI 지시문 확인: {llm.sync_model()}")
        except Exception as e:
            log(f"AI 지시문 갱신 실패 (이전 버전으로 진행): {e}")
        log("AI 모델 예열 중...")
        try:
            log(f"AI 예열 {llm.warmup():.0f}초")
        except Exception as e:
            log(f"AI 예열 실패: {e}")
    meta = {"started": datetime.now().isoformat(timespec="seconds"), "ai": ai_state, "apply": not a.no_apply,
            "faults": a.faults, "repeat": a.repeat}
    try:
        meta["os"] = run_all(only=["C01"], save=False, sim="F10" if a.dry_sim else None).context.get("os", "")
    except Exception:
        pass
    log(f"검증 시작: {' '.join(a.faults)} x{a.repeat}, AI {ai_state}, 결과 폴더 {OUT}")
    base = run_all(sim="F10" if a.dry_sim else None, save=False, gateway=None if a.dry_sim else Gateway())
    BASELINE.update({f.id: f.status.value for f in base.findings})
    for f in base.findings:
        if f.id == "C02":
            BASELINE_WIFI.update({k: str(f.metrics.get(k) or "") for k in ("ssid", "profile")})
    meta["baseline"] = {f.id: {"status": f.status.value, "summary": f.summary} for f in base.findings}
    bad = [f"{f.id} {f.status.ko} {f.summary}" for f in base.findings if f.status != Status.NORMAL]
    log("시작 전 상태: " + ("모두 정상" if not bad else " / ".join(bad)))

    recs = []
    for rnd in range(1, a.repeat + 1):
        for fid in a.faults:
            fid = fid.upper()
            if fid not in EXPECT:
                log(f"모르는 고장 {fid}, 건너뜀")
                continue
            log(f"===== {fid} {EXPECT[fid][2]} ({rnd}회차) =====")
            recs.append(one(fid, rnd, a, llm))
            (OUT / "results.json").write_text(json.dumps({"meta": meta, "results": recs}, ensure_ascii=False,
                                                         indent=1), encoding="utf-8")
            (OUT / "summary.md").write_text(summary_md(recs, meta), encoding="utf-8")

    st = fault_status(a.dry_sim)
    meta["ended"] = datetime.now().isoformat(timespec="seconds")
    meta["final_fault_status"] = st
    (OUT / "results.json").write_text(json.dumps({"meta": meta, "results": recs}, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    (OUT / "summary.md").write_text(summary_md(recs, meta), encoding="utf-8")
    log(f"검증 끝. 남은 고장: {st}")
    log(f"요약: {OUT / 'summary.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
