"""채팅 40개 채점 - 앱과 같은 길로 (11/27): 규칙(quick_parse) → Gemini → 계획 검사 → 말 단서와 맞춰 보기(check_against_words).

  python eval\\chat40_app.py                 와이파이가 연결된 상황 (Gemini만, 안 되면 규칙)
  python eval\\chat40_app.py --offline       와이파이가 끊긴 상황 (로컬 AI만)

문장·기대 답: eval/utterances.json, 문맥·강의실은 eval/local_llm_compare.py와 같음. Gemini 키는 dist/NetDoc_data/ai_settings.json
(출력하지 않음). Gemini 답은 eval/tape/에 기록·재생 (ai/tape.py). 결과: eval/results/chat40app_<시각>.md
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("NETDOC_AI_TAPE", str(ROOT / "eval" / "tape"))

from eval.local_llm_compare import AP_NAMES, CONTEXT, ROOMS, TASKS, grade  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--settings", default=str(ROOT / "dist" / "NetDoc_data" / "ai_settings.json"))
    ap.add_argument("--items", default=str(ROOT / "eval" / "utterances.json"), help="문장 묶음 (처음 보는 문장: eval/utterances_new.json)")
    a = ap.parse_args()
    from ai.gemini import HybridClient
    from ai.netdoc import OllamaClient
    from assist.agent import Agent, apply_choice, clarify
    st = json.loads(Path(a.settings).read_text(encoding="utf-8")) if Path(a.settings).exists() else {}
    llm = HybridClient(OllamaClient(), {"gemini_key": st.get("gemini_key") or "", "gemini_model": st.get("gemini_model") or "",
                                        "external": True})
    agent = Agent(llm)
    data = json.loads(Path(a.items).read_text(encoding="utf-8"))
    items = data["items"]
    rooms, here = data.get("rooms") or ROOMS, data.get("here") or "아리관306호"   # 실사용 문장은 그때의 강의실들 (12/2)
    tag = Path(a.items).stem.replace("utterances", "set") or "set"
    rows = []
    for it in items:
        t0 = time.perf_counter()
        try:
            out = agent.respond(it["text"], CONTEXT, rooms=rooms, here=here, tasks=TASKS, aps=AP_NAMES,
                                online=not a.offline)
        except Exception as e:
            out = {"action": "error", "reply": f"{type(e).__name__}: {e}", "source": "-"}
        q = clarify(out, it["text"], rooms, TASKS) if out.get("action") in ("plan", "cancel") else out   # 앱처럼 되묻기 (11/30)
        if q.get("action") == "ask" and q is not out:   # 되물었으면: 버튼 하나로 맞는 계획이 되는 선택지가 있으면 '되물어서 맞음'
            wrong, choice = ["되물었는데 맞는 선택지 없음"], None
            for opt in q["quick"]:
                r2 = apply_choice(q["draft"], opt, rooms) or {}
                o2 = ({"action": "plan", "plan": r2["plan"]} if "plan" in r2 else {"action": "cancel", "cancel_id": r2["cancel"]}
                      if "cancel" in r2 else None)
                if o2 and not grade(o2, o2.get("plan"), it["expect"]):
                    wrong, choice = [], opt
                    break
            out = dict(out, asked=q["reply"].splitlines()[-1], choice=choice)
        elif out.get("action") == "ask" and out.get("checked"):     # 비교 검사의 되묻기 (취소 단서 없음): '취소해'를 고르면 취소
            wrong = grade({"action": "cancel", "cancel_id": "a1b2c3d4"}, None, it["expect"])
            out = dict(out, asked=out["reply"], choice="취소해" if not wrong else None)
        else:
            wrong = grade(out, out.get("plan"), it["expect"])
        rows.append({"id": it["id"], "cat": it["cat"], "text": it["text"], "source": out.get("source"),
                     "sec": round(time.perf_counter() - t0, 1), "wrong": wrong, "checked": out.get("checked") or [],
                     "action": out.get("action"), "reply": (out.get("reply") or "")[:120], "asked": out.get("asked"),
                     "choice": out.get("choice")})
        mark = ("?" if out.get("asked") else "O") if not wrong else "X"
        print(f"{mark} {it['id']:>2} [{out.get('source')}] {it['text'][:30]}  {'; '.join(wrong)}"
              f"{'  (되물음: ' + str(out['asked'])[:40] + ' → ' + str(out.get('choice')) + ')' if out.get('asked') else ''}"
              f"{'  (고침: ' + ', '.join(out.get('checked')) + ')' if out.get('checked') else ''}", flush=True)
        if not a.offline:
            time.sleep(4.0)             # 무료 한도 (1분 횟수)
    ok = sum(not r["wrong"] for r in rows)
    asked_ok = sum(not r["wrong"] and bool(r.get("asked")) for r in rows)
    srcs = {}
    for r in rows:
        srcs[r["source"]] = srcs.get(r["source"], 0) + 1
    lines = [f"# 채팅 40개 - 앱과 같은 길 ({'와이파이 끊김: 로컬 AI' if a.offline else '연결됨: Gemini'}) {datetime.now():%Y-%m-%d %H:%M}",
             "", f"- 맞음 **{ok}/{len(rows)}** (그중 되물어서 맞음 {asked_ok}개: 질문 하나 + 버튼 하나), 답한 쪽 {srcs}, "
                 f"말 단서로 고친 것 {sum(bool(r['checked']) for r in rows)}개",
             f"- 시간 중간값 {sorted(r['sec'] for r in rows)[len(rows) // 2]}초", "", "| # | 분류 | 말 | 답한 쪽 | 틀린 것 | 고친 것 |",
             "|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['id']} | {r['cat']} | {r['text'][:40]} | {r['source']} | {'; '.join(r['wrong']) or 'O'} | "
                     f"{', '.join(r['checked'])} |")
    out = ROOT / "eval" / "results" / f"chat40app_{tag}_{'offline_' if a.offline else ''}{datetime.now():%Y%m%d_%H%M}.md"
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n맞음 {ok}/{len(rows)} (되물어서 맞음 {asked_ok})  {srcs}\n{out}")


if __name__ == "__main__":
    main()
