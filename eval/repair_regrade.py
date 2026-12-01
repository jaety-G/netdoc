"""고장 고치기 다시 채점: 저장된 고장 검증 원자료(검사 원자료)를 지금 규칙과 지금 로컬 AI(netdoc 모델)로 다시 판정한다.
PC에 고장을 만들지 않고 설정도 바꾸지 않는다 (판정만 다시). 원자료가 없는 고장(시뮬레이션만 한 F13)은 건너뛴다.

  python eval\\repair_regrade.py                               기본: 5차 검증 (eval_20261106_215420)
  python eval\\repair_regrade.py eval\\results\\eval_<시각>       다른 회차

결과: eval/results/repair_regrade_<시각>/summary.md, rows.jsonl
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from ai.netdoc import OllamaClient, diagnose, modelfile_base   # noqa: E402
from checks.diagnose import rule_diagnosis             # noqa: E402
from checks.runner import run_all                      # noqa: E402


def main() -> None:
    base = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "eval" / "results" / "eval_20261106_215420"
    d = json.loads((base / "results.json").read_text(encoding="utf-8"))
    cli = OllamaClient()
    model = f"{cli.model} ({modelfile_base((ROOT / 'ai' / 'Modelfile').read_text(encoding='utf-8'))})"
    rows = []
    for r in d["results"]:
        rd = base / "data" / "runs" / (r.get("run_id") or "-")
        if not r.get("run_id") or not rd.exists():
            print(r["fault"], "원자료 없음, 건너뜀")
            continue
        run = run_all(replay=rd, save=False)
        rule = rule_diagnosis(run.findings)
        t = time.time()
        ai = diagnose(run.findings, cli)
        res = ai.get("result") or {}
        exp_root, exp_fix = r["expected_root"], r["expected_fix"]
        rx = res.get("prescriptions") or []
        row = {"fault": r["fault"], "desc": r["desc"], "exp_root": exp_root, "exp_fix": exp_fix,
               "rule_root": rule.get("root_cause_check") == exp_root,
               "ai_root": res.get("root_cause_check") == exp_root,
               "ai_rx": (exp_fix in rx) if exp_fix else not rx,      # 정상 PC는 처방 없음이 맞음
               "ai_got": [res.get("root_cause_check"), rx], "ok": ai.get("ok"), "sec": round(time.time() - t, 1)}
        rows.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)
    n = len(rows)
    cnt = lambda k: sum(1 for x in rows if x[k])    # noqa: E731
    secs = sorted(x["sec"] for x in rows)
    out = ROOT / "eval" / "results" / f"repair_regrade_{datetime.now():%Y%m%d_%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "rows.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows), encoding="utf-8")
    lines = [f"# 고장 고치기 다시 채점 ({datetime.now():%Y-%m-%d %H:%M})", "",
             f"- 원자료: `{base.relative_to(ROOT) if base.is_relative_to(ROOT) else base}` (고장 {n}종, 원자료 없는 고장은 뺌)",
             f"- 지금 규칙 원인 **{cnt('rule_root')}/{n}**",
             f"- 지금 로컬 AI(`{model}`) 원인 **{cnt('ai_root')}/{n}**, 처방 **{cnt('ai_rx')}/{n}**, 시간 중앙값 {secs[n // 2] if n else '-'}초",
             "- PC에 고장을 만들지 않고 저장된 검사 원자료로 판정만 다시 함", "",
             "| 고장 | 내용 | 기대 원인 | 기대 처방 | 규칙 | AI 원인 | AI 처방 | AI 답 |", "|---|---|---|---|---|---|---|---|"]
    lines += [f"| {x['fault']} | {x['desc']} | {x['exp_root'] or '-'} | {x['exp_fix'] or '-'} | {'O' if x['rule_root'] else 'X'} | "
              f"{'O' if x['ai_root'] else 'X'} | {'O' if x['ai_rx'] else 'X'} | {x['ai_got'][0] or '-'} {', '.join(x['ai_got'][1]) or '-'} |"
              for x in rows]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:6]))
    print("결과:", out)


if __name__ == "__main__":
    main()
