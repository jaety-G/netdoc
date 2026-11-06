"""검사 실행기 명령줄.

  python -m checks                 내 PC 실제 검사 (Windows, 관리자 권한 권장)
  python -m checks --sim F01       시뮬레이션 고장으로 판정 (어느 OS에서나)
  python -m checks --sim all       시뮬레이션 전체를 돌려 기대 결과와 비교
  python -m checks --replay runs/run_20261107_101500   저장된 원자료로 다시 판정
  python -m checks --only C04 C05  일부 검사만
  python -m checks --json          결과를 JSON으로
"""
from __future__ import annotations

import argparse
import json
import sys

from .diagnose import rule_diagnosis
from .runner import run_all
from .summary import llm_text, overall, table


def _print_run(run, as_json: bool) -> dict:
    diag = rule_diagnosis(run.findings)
    if as_json:
        print(json.dumps(run.to_dict() | {"rule_diagnosis": diag, "llm_input": llm_text(run.findings)},
                         ensure_ascii=False, indent=1))
        return diag
    print(f"\n[{run.run_id}] {run.mode}  {run.duration_ms / 1000:.1f}초  종합: {overall(run.findings).ko}")
    for n in run.notes:
        print(f"  * {n}")
    print(table(run.findings))
    print("\n--- LLM 입력 ---")
    print(llm_text(run.findings))
    print("\n--- 규칙 진단 ---")
    print(f"{diag['status']} | {diag['title']} | 원인 {diag['root_cause_check'] or '-'} | "
          f"처방 {', '.join(diag['prescriptions']) or '-'} | 결과 {', '.join(diag['consequences']) or '-'}")
    print(f"  {diag['cause']}")
    if run.raw_dir:
        print(f"\n원자료: {run.raw_dir}")
    return diag


def main(argv=None) -> int:
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="python -m checks", description="넷닥 기본 검사 C01~C10")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--sim", metavar="ID", help="시뮬레이션 시나리오 (F01~F10, X01, X02, all)")
    g.add_argument("--replay", metavar="DIR", help="저장된 runs/<run_id> 폴더")
    ap.add_argument("--only", nargs="+", metavar="CXX", help="이 검사만 실행")
    ap.add_argument("--json", action="store_true", help="JSON 출력")
    ap.add_argument("--no-save", action="store_true", help="runs/에 저장하지 않음")
    a = ap.parse_args(argv)

    if a.sim and a.sim.lower() == "all":
        from .simulate import SCENARIOS
        bad = 0
        for sid, (desc, _, exp) in SCENARIOS.items():
            run = run_all(sim=sid, save=False)
            d = rule_diagnosis(run.findings)
            ok = d["root_cause_check"] == exp["root"] and d["prescriptions"] == exp["rx"]
            bad += not ok
            print(f"{'통과' if ok else '실패'}  {sid} {desc:<28} → {d['title']} "
                  f"({d['root_cause_check'] or '-'}, {', '.join(d['prescriptions']) or '-'})"
                  + ("" if ok else f"   기대: {exp['root'] or '-'}, {', '.join(exp['rx']) or '-'}"))
        print(f"\n{len(SCENARIOS) - bad}/{len(SCENARIOS)} 통과")
        return 1 if bad else 0

    def progress(f):
        if not a.json and not a.sim and not a.replay:
            print(f"  ... {f.id} {f.name} {f.status.ko}", flush=True)

    if not a.sim and not a.replay and not a.json:
        print("검사 중 (약 15~30초)...")
    run = run_all(sim=a.sim, replay=a.replay, save=not a.no_save,
                  only=[x.upper() for x in a.only] if a.only else None, progress=progress)
    _print_run(run, a.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
