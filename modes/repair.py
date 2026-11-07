"""A 모드: 연결 복구 (인터넷이 안 돼요 / 자주 끊겨요).

라운드마다
  1. 규칙 진단. '확정'(검사값으로 원인이 가려짐)이면 규칙 처방을 그대로 쓴다
  2. '짐작'이거나 앞 라운드가 실패했으면 AI가 원인을 다시 따져 처방을 고른다 (AI 처방을 먼저, 규칙 처방은 뒤에)
  3. 되돌릴 수 없는 P22·보안 설정 P23만 사용자에게 확인하고, 나머지는 바로 적용
     (처방 엔진: 백업 → 적용 → 확인 → 효과 없으면 되돌림 → 기본 검사 재실행)
  4. 안 고쳐지면 시도한 처방과 결과를 AI에게 넘겨 다음 라운드 (최대 MAX_ROUNDS)
AI가 없거나 실패하면 규칙만으로 같은 흐름을 돈다 (2라운드부터는 새 처방이 없으면 멈춤).
"""
from __future__ import annotations

from typing import Callable

from checks.diagnose import rule_diagnosis
from checks.models import Finding
from checks.runner import Run
from prescriptions import engine
from prescriptions.catalog import CATALOG, applicable

MAX_ROUNDS = 3
WORKAROUNDS = ("P19", "P22")   # 원인을 고치지 않는 우회·전부 초기화는 뒤로
CONFIRM = {
    "P22": "네트워크 설정을 처음 상태로 초기화해요. 재부팅해야 적용되고 되돌릴 수 없어요.",
    "P23": "Windows 방화벽의 '나가는 연결 기본 차단'을 허용으로 바꿔요. 보안 프로그램이 일부러 막은 것일 수 있어요.",
}

AiFn = Callable[[list[Finding], list[dict]], dict | None]   # (검사 결과, 시도 기록) → diagnose() 결과 또는 None
ConfirmFn = Callable[[str, str], bool]                     # (처방 ID, 설명) → 사용자가 허락했는가


def make_plan(rule: dict, ai: dict | None, tried: set[str], *, use_ai: bool) -> tuple[list[str], str, dict]:
    """반환: (처방 순서, 고른 주체 rule/ai, chosen_by 표)"""
    rule_rx = list(rule.get("prescriptions") or [])
    ai_rx = list((ai or {}).get("result", {}).get("prescriptions") or []) if ai and ai.get("ok") else []
    if use_ai and ai_rx:
        plan, source = ai_rx + [r for r in rule_rx if r not in ai_rx], "ai"
    else:
        plan, source = rule_rx, "rule"
    plan = [r for r in dict.fromkeys(plan) if r not in tried and r in CATALOG]
    plan = [r for r in plan if r not in WORKAROUNDS] + [r for r in plan if r in WORKAROUNDS]
    chosen = {r: ("ai" if r in ai_rx and use_ai else "rule") for r in plan}
    return plan[:3], source, chosen


def run_repair(run: Run, *, backend, emit: Callable[[str, dict], None], ai_fn: AiFn | None = None,
               confirm: ConfirmFn | None = None, store=None, version: str = "",
               max_rounds: int = MAX_ROUNDS) -> dict:
    """run: 처음 기본 검사 결과. 반환: 보고서 dict (화면·기록용)"""
    first = rule_diagnosis(run.findings)
    cur = run
    history: list[dict] = []
    tried: set[str] = set()
    rounds: list[dict] = []
    stop = ""
    for n in range(1, max_rounds + 1):
        findings = cur.findings
        rule = rule_diagnosis(findings)
        # 정상이거나, 남은 것이 '주의'인데 고칠 처방이 없으면 끝 (예: DNS를 고친 뒤 남은 끊김 기록 '주의')
        if rule["status"] == "정상" or (rule["status"] == "주의" and not rule["prescriptions"]):
            stop = "resolved" if n > 1 else "normal"
            break
        use_ai = ai_fn is not None and (not rule.get("sure", True) or bool(history))
        ai = None
        if use_ai:
            emit("auto_ai_start", {"round": n, "why": "앞 처방이 효과가 없어 다시 추론" if history
                                   else "규칙만으로는 원인이 확실하지 않아 AI가 따져 봄"})
            ai = ai_fn(findings, history)
            emit("auto_ai", {"round": n, "ok": bool(ai and ai.get("ok")),
                             "result": (ai or {}).get("result"), "warnings": (ai or {}).get("warnings", []),
                             "error": (ai or {}).get("error")})
        plan, source, chosen = make_plan(rule, ai, tried, use_ai=use_ai)

        # 이 PC에 맞지 않는 처방은 묻기 전에 뺀다. P22·P23은 허락을 받는다
        by_id = {f.id: f for f in findings}
        final_plan: list[str] = []
        for r in plan:
            if r in CONFIRM and applicable(r, by_id)[0]:
                ok = bool(confirm and confirm(r, CONFIRM[r]))
                emit("auto_confirm", {"round": n, "rx": r, "allowed": ok})
                if not ok:
                    history.append({"rx": r, "status": "skipped", "message": "사용자가 허락하지 않음"})
                    tried.add(r)
                    continue
            final_plan.append(r)
        if not final_plan:
            stop = "no_more"
            break

        diag = (ai["result"] if source == "ai" and ai and ai.get("ok") else rule)
        emit("auto_round", {"round": n, "plan": final_plan, "source": source, "title": diag.get("title"),
                            "cause": diag.get("cause"), "rule_sure": rule.get("sure", True)})
        final = diag | {"rule": rule, "ai": (ai or {}).get("result"), "prescriptions": final_plan,
                        "prescriptions_source": source}
        out = engine.execute(final_plan, run_id=cur.run_id, findings=findings, final=final, backend=backend,
                             emit=emit, store=store, chosen_by=chosen, version=version)
        for s in out["steps"]:
            history.append({"rx": s["rx"], "status": s["status"], "message": s["message"]})
            tried.add(s["rx"])
        cmp = out["compare"]
        rounds.append({"round": n, "plan": final_plan, "source": source, "title": diag.get("title"),
                       "cause": diag.get("cause"), "steps": out["steps"], "compare": cmp})
        cur = out["after_run"]
        if getattr(cur, "context", None) and cur.context.get("adapter") and hasattr(backend, "ctx"):
            backend.ctx = cur.context
        after = cmp["after"]["diagnosis"]
        if after["status"] == "정상" or (after["status"] == "주의" and not after["prescriptions"]):
            stop = "resolved"
            break
        if any(s["status"] == "reboot" for s in out["steps"]):
            stop = "reboot"
            break
        if not cmp.get("rechecked"):
            if any(s["status"] in ("guide", "report") for s in out["steps"]):
                stop = "guide"       # 안내·신고서뿐: 설정을 바꾸지 않았음
                break
            continue                 # 전부 '이 PC에 안 맞음'으로 빠짐 → 다음 라운드에서 다른 처방
    else:
        stop = "max_rounds"

    last = rule_diagnosis(cur.findings)
    steps = [s for r in rounds for s in r["steps"]]
    report = {
        "mode": "A", "outcome": stop,
        "before": {"status": first["status"], "title": first["title"], "cause": first["cause"]},
        "after": {"status": last["status"], "title": last["title"], "cause": last["cause"],
                  "fixable": last.get("fixable", True), "explain": last.get("explain")},
        "kept": [{"rx": s["rx"], "name": s["name"]} for s in steps if s["status"] in ("fixed", "enabled")],
        "reverted": [{"rx": s["rx"], "name": s["name"]} for s in steps if s["status"] == "rolled_back"],
        "guides": [{"rx": s["rx"], "name": s["name"], "text": s.get("text"), "path": s.get("path")}
                   for s in steps if s["status"] in ("guide", "report")],
        "needs_reboot": stop == "reboot",
        "rounds": rounds, "history": history,
        "first_run_id": run.run_id, "last_run_id": cur.run_id,
        "summary": summarize(stop, first, last),
    }
    emit("auto_done", report)
    report["last_run"] = cur
    return report


def summarize(stop: str, first: dict, last: dict) -> str:
    note = f" (참고: {last['title']})" if last["status"] == "주의" else ""
    if stop == "normal":
        return "지금 연결에는 문제가 없어요." + note
    if stop == "resolved":
        return f"고쳤어요: {first['title']}" + note
    if stop == "reboot":
        return "네트워크 설정을 초기화했어요. PC를 다시 시작하면 적용돼요."
    if not last.get("fixable", True):
        return f"PC에서는 고칠 수 없는 문제예요: {last['title']}"
    if stop == "guide":
        return f"직접 확인이 필요해요: {last['title']}"
    return f"아직 해결하지 못했어요: {last['title']}"
