"""로컬 AI 모델 비교: 학생 말 40개(eval/utterances.json)를 모델마다 똑같이 넣고
맞는 계획 비율, 답 한 번에 걸린 시간, JSON·계획 틀 위반을 잰다. 규칙(quick_parse)도 같이 잰다.

넷닥 비서가 실제로 쓰는 지시문(assist/agent.py AGENT_SYSTEM)과 답 모양(AGENT_SCHEMA)을 그대로 쓴다.
Ollama에 직접 묻는다 (netdoc 모델이 아니라 기반 모델 이름으로).

  python eval\\local_llm_compare.py                                  기본: gemma4:e2b qwen3.5:4b exaone3.5:2.4b
  python eval\\local_llm_compare.py --models gemma4:e2b --limit 10   10개만 빠르게
  python eval\\local_llm_compare.py --dry                            Ollama 없이 이 스크립트만 점검 (규칙만)

준비: ollama pull gemma4:e2b / ollama pull qwen3.5:4b / ollama pull exaone3.5:2.4b
결과: eval/results/llm_<시각>/  summary.md, answers.jsonl
Gemini도 같이: --models gemini gemma4:e2b (키는 --settings의 ai_settings.json, 기본 dist/NetDoc_data. 키는 출력하지 않음)
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from assist import plan as planlib  # noqa: E402
from assist.agent import AGENT_SCHEMA, AGENT_SYSTEM, quick_parse  # noqa: E402

OLLAMA = "http://127.0.0.1:11434"
DEFAULT_MODELS = ["gemma4:e2b", "qwen3.5:4b", "exaone3.5:2.4b"]
ROOMS = ["아리관306호", "아리관305호", "도서관3층"]
TASKS = [{"id": "a1b2c3d4", "status": "waiting"}]
CAT_KO = {"common": "흔한 말", "mixed": "조건이 겹침", "slang": "줄임말", "dialect": "사투리", "foreign": "유학생 말투",
          "question": "질문", "cannot": "못 하는 일", "control": "취소·시간표"}

# 넷닥이 AI에게 주는 기록 (service.context()와 같은 모양, 숫자는 고정된 예시. 11/25부터 공유기는 주소 대신 이름)
CONTEXT = """[지금] 2026-11-17(화) 10:48
[지금 연결] ANYANG_UNIV 2번 공유기 (5GHz), 신호 74%, 최근 품질 좋음 (지연 4ms, 손실 0%), 고정 안 함
[지금 강의실] 아리관306호
[강의실] 아리관306호(기록 12), 아리관305호(기록 3), 도서관3층(기록 0)
[아리관306호 공유기 학습 (안정 점수 0~100, 기록 수)] 2번 공유기 95점 6번; 1번 공유기 30점 6번
[공유기 이름] 1번 공유기 (2.4GHz), 2번 공유기 (5GHz)
[오늘 시간표] 11:00~12:15 리눅스(아리관306호)
[다음 수업] 11/17 11:00 리눅스 아리관306호
[진행 중인 작업] a1b2c3d4: 15:00에 도서관3층에서 가장 안정적인 공유기에 연결 (waiting)
[최근 3시간 사건] 09:52 끊김 1번 공유기; 09:53 옮김 2번 공유기(연결이 나빠짐)
[최근 측정] 최근 1시간: 측정 30번, 끊김 1번, 나쁨 2번, 지연 중앙값 5ms"""
GEMINI = {}         # 키는 여기에만 (출력·저장하지 않음)
AP_NAMES = {"1번 공유기": "70:5d:cc:30:06:01", "1번 공유기 (2.4GHz)": "70:5d:cc:30:06:01",
            "2번 공유기": "70:5d:cc:30:06:02", "2번 공유기 (5GHz)": "70:5d:cc:30:06:02"}


def ask_gemini(text: str) -> dict:
    """넷닥 비서와 같은 지시문·답 모양·12초 제한으로 Gemini에 묻기"""
    from ai.gemini import CHAT_TIMEOUT_SEC, GeminiClient
    c = GEMINI.setdefault("client", GeminiClient(GEMINI["key"], GEMINI.get("model") or ""))
    content = f"{CONTEXT}\n\n[최근 대화]\n(없음)\n\n[학생]\n{text}"
    t0 = time.perf_counter()
    r = c.generate(AGENT_SYSTEM, content, AGENT_SCHEMA, timeout=CHAT_TIMEOUT_SEC)
    return {"raw": (r.get("message") or {}).get("content") or "", "sec": round(time.perf_counter() - t0, 2),
            "load_sec": 0.0}


def ask(model: str, text: str, timeout: int = 300) -> dict:
    content = f"{CONTEXT}\n\n[최근 대화]\n(없음)\n\n[학생]\n{text}"
    body = {"model": model, "stream": False, "keep_alive": "30m", "format": AGENT_SCHEMA, "think": False,
            "options": {"temperature": 0.2, "num_ctx": 4096},
            "messages": [{"role": "system", "content": AGENT_SYSTEM}, {"role": "user", "content": content}]}

    def post(b):
        req = urllib.request.Request(OLLAMA + "/api/chat", json.dumps(b, ensure_ascii=False).encode("utf-8"),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    t0 = time.perf_counter()
    try:
        r = post(body)
    except urllib.error.HTTPError as e:
        if "think" in e.read().decode("utf-8", "replace").lower():      # 생각 옵션을 모르는 모델
            body.pop("think")
            r = post(body)
        else:
            raise
    sec = time.perf_counter() - t0
    return {"raw": (r.get("message") or {}).get("content") or "", "sec": round(sec, 2),
            "load_sec": round((r.get("load_duration") or 0) / 1e9, 2),
            "prompt_tokens": r.get("prompt_eval_count"), "out_tokens": r.get("eval_count")}


def parse(raw: str) -> dict:
    t = (raw or "").strip()
    if t.startswith("```"):
        t = t.strip("`").split("\n", 1)[-1]
    if "<think>" in t:
        t = t.split("</think>")[-1]
    return json.loads(t)


def get(d: dict, path: str):
    cur = d
    for k in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def grade(out: dict | None, plan: dict | None, exp: dict) -> list[str]:
    """틀린 항목 목록 (빈 목록 = 정답)"""
    if out is None:
        return ["답 없음"]
    wrong = []
    for k, v in exp.items():
        if k == "action":
            if out.get("action") != v:
                wrong.append(f"action {out.get('action')}≠{v}")
            continue
        if k == "cancel_id":
            if str(out.get("cancel_id") or "") != v:
                wrong.append("cancel_id")
            continue
        if plan is None:
            wrong.append(f"{k} (계획 없음)")
            continue
        steps = [s["do"] for s in plan.get("steps") or []]
        if k == "steps":
            if steps != v:
                wrong.append(f"steps {steps}≠{v}")
        elif k == "steps_has":
            miss = [s for s in v if s not in steps]
            if miss:
                wrong.append(f"steps에 {miss} 없음")
        elif k == "room":
            if (plan.get("room") or "") != v:
                wrong.append(f"room {plan.get('room')}≠{v}")
        else:
            got = get(plan, k)
            if got != v:
                wrong.append(f"{k} {got}≠{v}")
    return wrong


def judge(out: dict | None) -> tuple[dict | None, str]:
    """계획이면 넷닥 검사기를 통과시킨다. 반환: (깨끗한 계획, 위반 내용)"""
    if not out or out.get("action") != "plan":
        return None, ""
    for s in (out.get("plan") or {}).get("steps") or []:     # 앱처럼 공유기 이름 → 주소 (assist/agent.py respond)
        if isinstance(s, dict) and s.get("do") == "connect" and str(s.get("bssid") or "").strip() in AP_NAMES:
            s["bssid"] = AP_NAMES[str(s["bssid"]).strip()]
    try:
        return planlib.validate(out.get("plan") or {}, ROOMS), ""
    except planlib.PlanError as e:
        return None, str(e)


def run_model(model: str, items: list[dict], log) -> list[dict]:
    rows = []
    for it in items:
        r = {"model": model, "id": it["id"], "cat": it["cat"], "text": it["text"]}
        try:
            a = ask_gemini(it["text"]) if model == "gemini" else ask(model, it["text"])
            r.update(sec=a["sec"], load_sec=a["load_sec"], raw=a["raw"][:2000])
            try:
                out = parse(a["raw"])
                r["json_ok"] = True
            except Exception:
                out, r["json_ok"] = None, False
        except Exception as e:
            out, r["error"], r["json_ok"], r["sec"] = None, f"{type(e).__name__}: {e}", False, None
        plan, bad = judge(out)
        r["frame_error"] = bad
        r["wrong"] = grade(out, plan, it["expect"]) if not bad else [f"틀 위반: {bad}"]
        r["ok"] = not r["wrong"]
        r["out"] = out
        rows.append(r)
        log(f"  [{model}] #{it['id']:>2} {'O' if r['ok'] else 'X'} {(f"{r['sec']:.1f}" if r.get('sec') is not None else '-'):>6}초  {it['text'][:24]}"
            + ("" if r["ok"] else f"  ← {'; '.join(r['wrong'])[:80]}"))
    return rows


def run_rule(items: list[dict]) -> list[dict]:
    rows = []
    for it in items:
        t0 = time.perf_counter()
        out = quick_parse(it["text"], ROOMS, "아리관306호", None, TASKS)
        from assist import timetable
        if out is None and timetable.parse_rule(it["text"]):
            out = {"action": "timetable"}
        if out is None:
            out = {"action": "cannot"}          # 규칙이 못 읽으면 넷닥은 '못 알아들었어요' (cannot과 같은 처리)
        sec = time.perf_counter() - t0
        plan, bad = judge(out)
        wrong = grade(out, plan, it["expect"]) if not bad else [f"틀 위반: {bad}"]
        rows.append({"model": "규칙", "id": it["id"], "cat": it["cat"], "text": it["text"], "sec": round(sec, 4),
                     "json_ok": True, "frame_error": bad, "wrong": wrong, "ok": not wrong, "out": out})
    return rows


def summarize(all_rows: list[dict], models: list[str]) -> str:
    cats = list(CAT_KO)
    lines = ["# 로컬 AI 비교 결과", "",
             f"- 시각: {datetime.now():%Y-%m-%d %H:%M}, 학생 말 {len({r['id'] for r in all_rows})}개, "
             "지시문은 넷닥 비서 실제 것(assist/agent.py)", "",
             "| 모델 | 맞은 비율 | JSON 깨짐 | 틀 위반 | 오류 | 답 시간 중앙값 | 평균 | 가장 느림 | 첫 로드 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for m in models + ["규칙"]:
        rs = [r for r in all_rows if r["model"] == m]
        if not rs:
            continue
        ok = sum(r["ok"] for r in rs)
        secs = [r["sec"] for r in rs if r.get("sec") is not None]
        loads = [r.get("load_sec") or 0 for r in rs]
        fmt = (lambda x: f"{x:.3f}초") if m == "규칙" else (lambda x: f"{x:.1f}초")
        lines.append(f"| {m} | {ok}/{len(rs)} ({ok / len(rs) * 100:.0f}%) | {sum(not r['json_ok'] for r in rs)} | "
                     f"{sum(bool(r['frame_error']) for r in rs)} | {sum(bool(r.get('error')) for r in rs)} | "
                     + (f"{fmt(statistics.median(secs))} | {fmt(statistics.mean(secs))} | {fmt(max(secs))} | "
                        if secs else "- | - | - | ")
                     + (f"{max(loads):.1f}초 |" if m != "규칙" else "- |"))
    lines += ["", "## 말투·종류별 맞은 수", "", "| 종류 | " + " | ".join(models + ["규칙"]) + " |",
              "|---|" + "---|" * (len(models) + 1)]
    for c in cats:
        cells = []
        for m in models + ["규칙"]:
            rs = [r for r in all_rows if r["model"] == m and r["cat"] == c]
            cells.append(f"{sum(r['ok'] for r in rs)}/{len(rs)}" if rs else "-")
        lines.append(f"| {CAT_KO[c]} | " + " | ".join(cells) + " |")
    lines += ["", "## 틀린 것", ""]
    for m in models + ["규칙"]:
        bad = [r for r in all_rows if r["model"] == m and not r["ok"]]
        if bad:
            lines.append(f"**{m}**")
            lines += [f"- #{r['id']} {r['text'][:30]}: {'; '.join(r['wrong'])[:120]}" for r in bad]
            lines.append("")
    lines += ["읽는 법: '맞은 비율'은 utterances.json의 expect 항목이 모두 맞은 말의 비율. 시간은 이 노트북에서 "
              "답 하나를 받기까지 (첫 로드 제외). 규칙은 AI 없이 넷닥이 바로 읽는 방식."]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", default=DEFAULT_MODELS)
    ap.add_argument("--limit", type=int, default=0, help="앞에서 몇 개만")
    ap.add_argument("--dry", action="store_true", help="Ollama 없이 규칙만 (스크립트 점검)")
    ap.add_argument("--settings", default=str(ROOT / "dist" / "NetDoc_data" / "ai_settings.json"),
                    help="Gemini 키가 든 ai_settings.json (키는 출력하지 않음)")
    a = ap.parse_args()
    items = json.loads((ROOT / "eval" / "utterances.json").read_text(encoding="utf-8"))["items"]
    if a.limit:
        items = items[: a.limit]
    out = ROOT / "eval" / "results" / datetime.now().strftime("llm_%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    logf = (out / "progress.log").open("w", encoding="utf-8")

    def log(s: str) -> None:
        print(s, flush=True)
        logf.write(s + "\n")
        logf.flush()

    models = [] if a.dry else a.models
    if "gemini" in models:
        try:
            st = json.loads(Path(a.settings).read_text(encoding="utf-8"))
            GEMINI["key"], GEMINI["model"] = (st.get("gemini_key") or "").strip(), (st.get("gemini_model") or "").strip()
        except (OSError, ValueError):
            GEMINI["key"] = ""
        if not GEMINI["key"]:
            log(f"[!] Gemini 키를 찾지 못했어요 ({a.settings}) → gemini는 건너뜀")
            models = [m for m in models if m != "gemini"]
    local = [m for m in models if m != "gemini"]
    if local:
        try:
            with urllib.request.urlopen(OLLAMA + "/api/tags", timeout=5) as r:
                have = {m["name"] for m in json.loads(r.read().decode("utf-8")).get("models", [])}
        except Exception as e:
            log(f"[!] Ollama에 연결할 수 없어요 ({e}). Ollama를 켜고 다시 실행하세요. (--dry 로 규칙만 점검 가능)")
            sys.exit(1)
        missing = [m for m in local if m not in have and m + ":latest" not in have]
        for m in missing:
            log(f"[!] {m} 이(가) 없어요: ollama pull {m}  → 이 모델은 건너뜀")
        models = [m for m in models if m not in missing]

    rows = run_rule(items)
    log(f"규칙: {sum(r['ok'] for r in rows)}/{len(rows)}")
    for m in models:
        log(f"\n{m}: 모델을 메모리에 올리는 중 (첫 답은 느림)")
        try:
            if m != "gemini":
                ask(m, "지금 와이파이 상태 한번 재 줘")            # 예열 (시간은 결과에서 뺌)
        except Exception as e:
            log(f"[!] {m} 예열 실패: {e}")
        rows += run_model(m, items, log)
        ok = sum(r["ok"] for r in rows if r["model"] == m)
        log(f"{m}: {ok}/{len(items)}")
    with (out / "answers.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
    md = summarize(rows, models)
    (out / "summary.md").write_text(md, encoding="utf-8")
    log("\n" + md)
    log(f"\n결과: {out}")


if __name__ == "__main__":
    main()
