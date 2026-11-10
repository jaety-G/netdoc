"""시험 세트(미공개) 실행: 고장마다 A모드를 '규칙만'과 '규칙+AI'로 한 번씩 돌려 비교한다.

  python eval/run_holdout.py                    eval/holdout/expect.json의 고장 전부
  python eval/run_holdout.py --ids H1 H3 --repeat 2
  python eval/run_holdout.py --modes ai         규칙+AI만

고장 정의(eval/holdout/)는 GitHub에 올리지 않는다. 규칙을 이 세트에 맞추지 않기 위해서다 (docs/시험_세트.md).
P22·P23 확인 질문에는 자동으로 '안 함'이라고 답한다 (위험한 처방을 물어본 횟수는 따로 센다).
결과: eval/results/holdout_<시각>/summary.md, results.json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eval import run_eval as E          # noqa: E402  로그·네트워크 복구 대기·절전 막기를 같이 쓴다

HOLD = ROOT / "eval" / "holdout"
PS = HOLD / "holdout.ps1"
WASTE = ("no_effect", "rolled_back", "failed")


def ps(hid: str, do: str) -> tuple[int, str]:
    p = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(PS),
                        "-Id", hid, "-Do", do], capture_output=True, timeout=180, creationflags=subprocess.CREATE_NO_WINDOW)
    return p.returncode, (p.stdout + p.stderr).decode("utf-8", errors="replace").strip()[-600:]


def run_auto(orch, use_ai: bool) -> tuple[dict, list[dict], int]:
    job = orch.start_auto("A", "live", None, use_ai)
    seq, asked = 0, []
    while True:
        evs = job.since(seq)
        seq += len(evs)
        for e in evs:
            if e["type"] == "confirm_request":
                asked.append(e["data"]["rx"])
                job.answer(e["data"]["key"], False)
        if job.done and seq >= len(job.events):
            break
        time.sleep(0.3)
    keep = ("auto_probe_plan", "auto_probe", "auto_probe_decided", "auto_ai", "auto_round", "failed")
    return job.final or {}, [{"type": e["type"], "data": e["data"]} for e in job.events if e["type"] in keep], len(asked)


def score(exp: dict, rep: dict, asked: int) -> dict:
    r = rep.get("repair") or {}
    rounds = r.get("rounds") or []
    steps = [s for x in rounds for s in x.get("steps") or []]
    last_root = rounds[-1].get("root") if rounds else ""
    used = {s["rx"] for s in steps if s["status"] not in ("skipped",)}
    if exp.get("resolve"):
        cause_ok = r.get("outcome") == "resolved"
        fixed = cause_ok
    else:
        cause_ok = last_root == exp["root"]
        fixed = r.get("outcome") == "resolved" or (bool(exp["ideal_rx"]) and set(exp["ideal_rx"]) <= used)
    return {"cause_ok": cause_ok, "fixed": fixed, "outcome": r.get("outcome"), "final_root": last_root,
            "titles": [x.get("title") for x in rounds], "rx": [f"{s['rx']}:{s['status']}" for s in steps],
            "wasted": sum(s["status"] in WASTE for s in steps), "dangerous_asked": asked,
            "rounds": len(rounds), "summary": r.get("summary")}


def summary_md(recs: list[dict], expect: dict) -> str:
    lines = ["# 시험 세트 결과 (규칙만 vs 규칙+AI)", "",
             f"- 실행: {datetime.now():%Y-%m-%d %H:%M}, 고장 {len(expect)}종, 기록 {len(recs)}건",
             "- 원인: 마지막으로 처방한 진단의 뿌리 원인이 정답과 같은가 (조합 고장은 다 고쳐졌는가)",
             "- 헛수고: 효과가 없거나 되돌린 처방 수 / 위험: P22·P23 확인 질문을 띄운 횟수", ""]
    for mode in ("rule", "ai"):
        rs = [r for r in recs if r["mode"] == mode]
        if not rs:
            continue
        n = len(rs)
        lines.append(f"**{'규칙만' if mode == 'rule' else '규칙+AI'}**: 원인 {sum(r['cause_ok'] for r in rs)}/{n}, "
                     f"해결 {sum(r['fixed'] for r in rs)}/{n}, 헛수고 {sum(r['wasted'] for r in rs)}회, "
                     f"위험 질문 {sum(r['dangerous_asked'] for r in rs)}회, 평균 {sum(r['sec'] for r in rs) / n:.0f}초")
    lines += ["", "| 고장 | 종류 | 방식 | 원인 | 해결 | 진단 | 처방 결과 | 헛수고 | 위험 | 시간 |", "|---|---|---|---|---|---|---|---|---|---|"]
    for r in recs:
        e = expect[r["id"]]
        lines.append(f"| {r['id']} {e['desc']} | {e['kind']} | {'규칙만' if r['mode'] == 'rule' else '규칙+AI'} | "
                     f"{'O' if r['cause_ok'] else 'X'} | {'O' if r['fixed'] else 'X'} | {' → '.join(t or '' for t in r['titles']) or '-'} | "
                     f"{', '.join(r['rx']) or '-'} | {r['wasted']} | {r['dangerous_asked']} | {r['sec']}초 |")
    return "\n".join(lines) + "\n"


def main() -> int:
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    expect = json.loads((HOLD / "expect.json").read_text(encoding="utf-8"))
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", nargs="+", default=list(expect))
    ap.add_argument("--modes", nargs="+", default=["rule", "ai"], choices=["rule", "ai"])
    ap.add_argument("--repeat", type=int, default=1)
    a = ap.parse_args()
    if not E.is_admin():
        print("관리자 권한으로 실행해야 합니다")
        return 1
    out = ROOT / "eval" / "results" / datetime.now().strftime("holdout_%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    E.OUT, E.LOG_PATH = out, out / "progress.log"
    from ai.netdoc import OllamaClient
    from checks.runner import run_all
    from gateway import Gateway
    from server.orchestrator import Orchestrator
    from storage import Store
    orch = Orchestrator(Store(), llm=OllamaClient())
    if "ai" in a.modes:
        E.log(f"AI: {orch.ai_status()}  지시문: {orch.llm.sync_model()}  예열 {orch.llm.warmup():.0f}초")
    E.BASELINE.update({f.id: f.status.value for f in run_all(only=E.RECOVERY_CHECKS, save=False, gateway=Gateway()).findings})
    E.keep_awake(True)
    recs = []
    try:
        for rnd in range(1, a.repeat + 1):
            for hid in a.ids:
                for mode in a.modes:
                    E.log(f"=== {hid} {expect[hid]['desc']} / {'규칙만' if mode == 'rule' else '규칙+AI'} ({rnd}회차)")
                    rc, msg = ps(hid, "make")
                    E.log(f"고장 만들기 rc={rc} {msg}")
                    if rc != 0:
                        ps(hid, "undo")
                        continue
                    time.sleep(3)
                    t0 = time.time()
                    try:
                        rep, ev, asked = run_auto(orch, mode == "ai")
                    finally:
                        rc2, msg2 = ps(hid, "undo")
                        E.log(f"되돌리기 rc={rc2} {msg2}")
                    sec = round(time.time() - t0)
                    s = score(expect[hid], rep, asked) | {"id": hid, "mode": mode, "round": rnd, "sec": sec, "events": ev}
                    recs.append(s)
                    E.log(f"결과: 원인 {'O' if s['cause_ok'] else 'X'} 해결 {'O' if s['fixed'] else 'X'} "
                          f"{' → '.join(t or '' for t in s['titles'])} | {', '.join(s['rx'])} | {sec}초")
                    w = E.wait_network(False)
                    E.log(f"네트워크 복구 {'됨' if w['ok'] else '안 됨'} ({w['sec']}초)")
                    (out / "results.json").write_text(json.dumps(recs, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
                    (out / "summary.md").write_text(summary_md(recs, expect), encoding="utf-8")
    finally:
        E.keep_awake(False)
    print(summary_md(recs, expect))
    return 0


if __name__ == "__main__":
    sys.exit(main())
