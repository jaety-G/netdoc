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

import contextlib
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from checks.diagnose import MAIN, rule_diagnosis
from checks.models import Finding
from checks.runner import Run
from prescriptions import engine
from prescriptions.catalog import CATALOG, applicable
import netdoc_cancel

MAX_ROUNDS = 3
WORKAROUNDS = ("P19", "P22")   # 원인을 고치지 않는 우회·전부 초기화는 뒤로
SKIP_IN_AUTO = ("P13",)        # 신고서: 보내도 반영되기 어려워 자동 모드에서는 쓰지 않는다 (11/9). 대신 다른 공유기로 우회
CONFIRM = {
    "P22": "네트워크 설정을 처음 상태로 초기화해요. 재부팅해야 적용되고 되돌릴 수 없어요.",
    "P23": "Windows 방화벽의 '나가는 연결 기본 차단'을 허용으로 바꿔요. 보안 프로그램이 일부러 막은 것일 수 있어요.",
}

AiFn = Callable[[list[Finding], list[dict]], dict | None]   # (검사 결과, 시도 기록) → diagnose() 결과 또는 None
ConfirmFn = Callable[[str, str], bool]                     # (처방 ID, 설명) → 사용자가 허락했는가
GuideFn = Callable[[list[Finding], dict, list[dict]], dict | None]   # (검사 결과, AI 판단, 시도 기록) → 안내


def make_plan(rule: dict, ai: dict | None, tried: set[str], *, use_ai: bool) -> tuple[list[str], str, dict]:
    """반환: (처방 순서, 고른 주체 rule/ai, chosen_by 표)"""
    rule_rx = list(rule.get("prescriptions") or [])
    ai_rx = list((ai or {}).get("result", {}).get("prescriptions") or []) if ai and ai.get("ok") else []
    ai_root = (ai or {}).get("result", {}).get("root_cause_check") if ai and ai.get("ok") else None
    # AI가 규칙이 확인한 아래층 고장(예: 공유기 응답 없음 C04)을 건너뛰고 위층(C07 웹)을 원인으로 짚으면 받지 않음:
    # 아래층이 끊겼으면 위층 실패는 그 결과일 뿐 (실제 PC 11/9 학교: C04 손실 100%인데 AI가 '공유기까지 정상, 특정 사이트 차단'
    # → 네트워크 초기화 P22 제안)
    r_root = rule.get("root_cause_check")
    if (ai_root in MAIN and r_root in MAIN and MAIN.index(ai_root) > MAIN.index(r_root)
            and rule.get("status") == "문제"):
        ai_rx = []
    if use_ai and ai_rx:
        # AI가 규칙과 같은 원인을 짚으면 규칙 처방도 뒤에 붙이고, 다른 원인을 짚으면 AI 처방만 쓴다
        # (규칙이 '짐작'일 때만 AI가 정하므로. 예: ping만 막힌 PC에서 규칙의 재연결·어댑터 재시작은 헛수고)
        same = ai_root == rule.get("root_cause_check")
        plan, source = ai_rx + ([r for r in rule_rx if r not in ai_rx] if same else []), "ai"
    else:
        plan, source = rule_rx, "rule"
    plan = [r for r in dict.fromkeys(plan) if r not in tried and r in CATALOG and r not in SKIP_IN_AUTO]
    plan = [r for r in plan if r not in WORKAROUNDS] + [r for r in plan if r in WORKAROUNDS]
    chosen = {r: ("ai" if r in ai_rx and use_ai else "rule") for r in plan}
    return plan[:3], source, chosen


def ai_guide_ok(rule: dict, ai: dict | None, findings: list[Finding]) -> bool:
    """AI가 규칙과 다른 원인을 짚었는데 고를 처방이 없을 때, 그 판단을 '직접 고치는 안내'로 받아들일지.
    근거가 검사 결과에 있어야 함: 뿌리 원인으로 짚은 검사가 실제로 '문제'나 '주의'여야 하고,
    규칙이 확인한 아래층 고장을 건너뛰면 안 된다 (11/11 시험 세트 H3: AI가 DNS 정책 규칙(NRPT)을 정확히 짚었는데
    처방이 없어 버려지고, 규칙의 주소 기억 지우기·네트워크 초기화 질문·공유기 우회까지 헛수고)"""
    if not (ai and ai.get("ok")):
        return False
    r = ai.get("result") or {}
    if r.get("prescriptions") or r.get("status") not in ("문제", "주의"):
        return False
    root, r_root = r.get("root_cause_check"), rule.get("root_cause_check")
    bad = {f.id for f in findings if f.status.value in ("problem", "warning")}
    if not root or root not in bad or root == r_root:
        return False
    if root in MAIN and r_root in MAIN and MAIN.index(root) > MAIN.index(r_root) and rule.get("status") == "문제":
        return False
    return True


def _call_ai(ai_fn: AiFn, findings, history, cancel=None):
    if cancel is not None and getattr(ai_fn, "cancellable", False):
        return ai_fn(findings, history, cancel=cancel)
    return ai_fn(findings, history)


def _drop_tried(ai: dict | None, tried: set[str]) -> dict | None:
    """미리 돌려 둔 AI 판단은 시도 기록 없이 만든 것이라, 그새 시도한 처방을 뺀다"""
    if not (ai and ai.get("ok")):
        return ai
    rx = [r for r in ai["result"].get("prescriptions") or [] if r not in tried]
    if len(rx) == len(ai["result"].get("prescriptions") or []):
        return ai
    return ai | {"result": ai["result"] | {"prescriptions": rx},
                 "warnings": list(ai.get("warnings") or []) + ["그새 시도한 처방은 뺌"]}


def _ai_event(n: int, ai: dict | None, **more) -> dict:
    return {"round": n, "ok": bool(ai and ai.get("ok")), "result": (ai or {}).get("result"), "model": (ai or {}).get("model"),
            "warnings": (ai or {}).get("warnings", []), "error": (ai or {}).get("error"), **more}


def run_repair(run: Run, *, backend, emit: Callable[[str, dict], None], ai_fn: AiFn | None = None,
               confirm: ConfirmFn | None = None, store=None, version: str = "",
               max_rounds: int = MAX_ROUNDS, guide_fn: GuideFn | None = None, parallel: bool = True,
               net_lock=None, symptom: str = "") -> dict:
    """run: 처음 기본 검사 결과. 반환: 보고서 dict (화면·기록용)
    guide_fn: 처방이 없는 원인을 AI가 짚었을 때 사용자용 안내를 쓰는 함수 (없으면 AI 판단의 설명으로)
    parallel: 규칙 처방을 하는 동안 AI가 미리 원인을 따져 둠 (규칙이 '짐작'일 때). 처방이 안 들으면 기다림 없이 이어서 씀
    net_lock: 설정을 바꾸는 처방과 AI의 추가 검사가 겹치지 않게 (재연결 중에 검사하면 엉뚱한 결과)
    symptom: 사용자가 한 줄로 적은 증상. 검사가 모두 정상이어도 AI가 그 증상을 추가 검사로 따져 봄"""
    first = rule_diagnosis(run.findings)
    cur = run
    history: list[dict] = []
    tried: set[str] = set()
    rounds: list[dict] = []
    stop = ""
    guide: dict | None = None
    note: dict | None = None
    lock = net_lock if net_lock is not None else contextlib.nullcontext()
    pool = ThreadPoolExecutor(max_workers=1) if ai_fn is not None and parallel else None
    bg: dict | None = None          # 미리 돌리는 AI {future, cancel, title, used}
    ready: dict | None = None       # 지금 검사 결과에 대해 이미 받아 둔 AI 판단

    # 증상을 말했는데 검사가 모두 정상: AI가 증상을 단서로 추가 검사를 골라 따져 봄 (예: '유튜브만 안 열려요')
    if symptom and ai_fn is not None and first["status"] == "정상":
        emit("auto_ai_start", {"round": 1, "why": "검사 10가지는 정상이라, 말씀하신 증상을 AI가 추가 검사로 따져 봐요"})
        ready = _call_ai(ai_fn, run.findings, [])
        emit("auto_ai", _ai_event(1, ready))

    try:
        for n in range(1, max_rounds + 1):
            if netdoc_cancel.requested():
                stop = "cancelled"
                break
            findings = cur.findings
            rule = rule_diagnosis(findings)
            # 정상이거나, 남은 것이 '주의'인데 고칠 처방이 없으면 끝 (예: DNS를 고친 뒤 남은 끊김 기록 '주의')
            # A의 목표는 '인터넷이 되게': 한 번 고친 뒤 웹이 되고 '주의'만 남으면 끝 (남은 손실·속도는 B가 맡음.
            # 실제 PC 11/9 학교: IP를 고친 뒤 남은 무선 손실 2%로 AI를 한 번 더 불러 2분 30초, 우회 2분)
            web_ok = any(f.id == "C07" and f.status.value == "normal" for f in findings)
            if rule["status"] == "정상" or (rule["status"] == "주의" and (not rule["prescriptions"] or (n > 1 and web_ok))):
                if n == 1 and ready is not None and ai_guide_ok(rule, ready, findings):
                    pass                         # 증상 따라 AI가 찾은 원인 → 아래에서 안내로
                else:
                    stop = "resolved" if n > 1 else "normal"
                    break
            # 규칙이 '짐작'이어도 처방이 가볍고(몇 초, 되돌릴 수 있음) 확인이 필요 없으면 규칙 처방부터 해 보고, 안 들을 때 AI.
            # AI는 이 노트북에서 한 번에 1~2.5분 (실제 PC 11/9 학교: IP 못 받음 → AI가 2분 35초 걸려 규칙과 같은 P03·P06을 고름)
            usable = [x for x in rule.get("prescriptions") or [] if x not in SKIP_IN_AUTO and x not in tried]
            light = bool(usable) and not (set(usable) & set(CONFIRM))
            use_ai = ai_fn is not None and (bool(history) or ready is not None
                                            or (not rule.get("sure", True) and not light))
            # 노트북↔공유기 구간(C04: 공유기 응답 없음·무선 손실)은 PC 처방이 안 들으면 AI에게 다시 묻지 않고
            # 다른 공유기로 우회하러 감. 이 구간은 어느 공유기에 붙었느냐가 가장 큼 (AI 한 번에 배터리로 2분 넘게 걸림.
            # 실제 PC 11/9 14:12: 끊긴 뒤 Windows가 신호 65% 공유기에 다시 붙어 공유기까지 손실 34%)
            if rule.get("root_cause_check") == "C04" and history:
                stop = "no_more"
                break
            ai = None
            if use_ai:
                if ready is not None:
                    ai, ready = ready, None
                elif bg and not bg["used"] and bg["title"] == rule["title"]:
                    # 규칙 처방을 하는 동안 AI가 미리 따져 둔 판단: 남은 시간만 기다린다
                    emit("auto_ai_start", {"round": n, "why": "규칙 처방을 하는 동안 AI가 미리 따져 둔 판단을 이어서 써요",
                                           "background": True, "waiting": not bg["future"].done()})
                    bg["used"] = True
                    ai = _drop_tried(bg["future"].result(), tried)
                    from modes import probe
                    if probe.carry_facts(bg["findings"], findings):
                        rule = rule_diagnosis(findings)      # 추가 검사가 찾은 사실(차단 규칙)을 지금 검사 결과에도
                    emit("auto_ai", _ai_event(n, ai, background=True))
                else:
                    if bg and not bg["used"]:
                        bg["cancel"].set()       # 상황이 바뀜 (다른 진단) → 미리 한 판단은 버리고 새로
                        bg["used"] = True
                    emit("auto_ai_start", {"round": n, "why": "앞 처방이 효과가 없어 다시 추론" if history
                                           else "규칙만으로는 원인이 확실하지 않아 AI가 따져 봄"})
                    ai = _call_ai(ai_fn, findings, history)
                    emit("auto_ai", _ai_event(n, ai))
            elif pool is not None and bg is None and not rule.get("sure", True):
                # 짐작인데 처방이 가벼워 규칙부터: 그동안 AI도 같이 출발 (안 들으면 기다림 없이 AI 판단으로)
                ev = threading.Event()
                emit("auto_ai_bg", {"round": n, "why": "규칙 처방을 하는 동안 AI가 미리 원인을 따져 둬요"})
                bg = {"future": pool.submit(_call_ai, ai_fn, findings, [], ev), "cancel": ev,
                      "title": rule["title"], "used": False, "findings": findings}

            # AI가 규칙과 다른 원인을 근거 있게 짚었는데 고칠 처방이 없음 → 엉뚱한 처방 대신 직접 고치는 안내로 끝
            if use_ai and ai_guide_ok(rule, ai, findings):
                g = None
                if guide_fn is not None:
                    emit("auto_guide_start", {"round": n, "title": ai["result"].get("title")})
                    try:
                        g = guide_fn(findings, ai["result"], history)
                    except Exception:        # 안내문 쓰기가 실패해도 AI 판단의 설명으로
                        g = None
                r = ai["result"]
                by_id = {f.id: f for f in findings}
                guide = (g or {"title": r.get("title"), "cause": r.get("cause"),
                               "evidence": [f"{c} {by_id[c].name}: {by_id[c].summary}" for c in r.get("evidence") or []
                                            if c in by_id],
                               "steps": [r.get("explain")] if r.get("explain") else [], "source": "ai_result"}) \
                    | {"root": r.get("root_cause_check"), "rule_title": rule.get("title")}
                emit("auto_guide", guide)
                stop = "ai_guide"
                break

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
                if rule["status"] == "정상":
                    stop = "normal"
                    note = (ai or {}).get("result") if ai and ai.get("ok") else None
                else:
                    stop = "no_more"
                break

            diag = (ai["result"] if source == "ai" and ai and ai.get("ok") else rule)
            emit("auto_round", {"round": n, "plan": final_plan, "source": source, "title": diag.get("title"),
                                "cause": diag.get("cause"), "rule_sure": rule.get("sure", True)})
            final = diag | {"rule": rule, "ai": (ai or {}).get("result"), "prescriptions": final_plan,
                            "prescriptions_source": source}
            with lock:
                out = engine.execute(final_plan, run_id=cur.run_id, findings=findings, final=final, backend=backend,
                                     emit=emit, store=store, chosen_by=chosen, version=version)
            for s in out["steps"]:
                history.append({"rx": s["rx"], "status": s["status"], "message": s["message"]})
                tried.add(s["rx"])
            cmp = out["compare"]
            rounds.append({"round": n, "plan": final_plan, "source": source, "title": diag.get("title"),
                           "root": diag.get("root_cause_check"),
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
    finally:
        # 미리 돌리던 AI가 필요 없어짐: 이미 끝났으면 참고로 남기고, 아직이면 멈춰 CPU를 돌려준다
        if bg and not bg["used"]:
            if bg["future"].done():
                try:
                    r = bg["future"].result()
                    if r and r.get("ok") and note is None:
                        note = r["result"]
                except Exception:
                    pass
            else:
                bg["cancel"].set()
                emit("auto_ai_cancel", {"why": "규칙 처방으로 끝나 미리 하던 AI 판단을 멈췄어요"})
        if ready is not None and ready.get("ok") and note is None:
            note = ready["result"]
        if pool is not None:
            pool.shutdown(wait=False)

    last = rule_diagnosis(cur.findings)
    steps = [s for r in rounds for s in r["steps"]]
    report = {
        "mode": "A", "outcome": stop,
        "before": {"status": first["status"], "title": first["title"], "cause": first["cause"]},
        "after": {"status": last["status"], "title": last["title"], "cause": last["cause"], "root": last["root_cause_check"],
                  "fixable": last.get("fixable", True), "explain": last.get("explain")},
        "kept": [{"rx": s["rx"], "name": s["name"]} for s in steps if s["status"] in ("fixed", "enabled")],
        "reverted": [{"rx": s["rx"], "name": s["name"]} for s in steps if s["status"] == "rolled_back"],
        "guides": [{"rx": s["rx"], "name": s["name"], "text": s.get("text"), "path": s.get("path")}
                   for s in steps if s["status"] in ("guide", "report")],
        "ai_guide": guide,
        "ai_note": {k: note.get(k) for k in ("title", "cause", "explain", "root_cause_check")} if note else None,
        "symptom": symptom or None,
        "needs_reboot": stop == "reboot",
        "rounds": rounds, "history": history,
        "first_run_id": run.run_id, "last_run_id": cur.run_id,
        "summary": summarize(stop, first, last, guide),
    }
    emit("auto_done", report)
    report["last_run"] = cur
    return report


def summarize(stop: str, first: dict, last: dict, guide: dict | None = None) -> str:
    note = f" (참고: {last['title']})" if last["status"] == "주의" else ""
    if stop == "ai_guide" and guide:
        return f"원인을 찾았어요: {guide.get('title')}. 자동으로 고칠 수 없는 설정이라 직접 확인해 주세요."
    if stop == "normal":
        return "지금 연결에는 문제가 없어요." + note
    if stop == "resolved":
        return f"고쳤어요: {first['title']}" + note
    if stop == "reboot":
        return "네트워크 설정을 초기화했어요. PC를 다시 시작하면 적용돼요."
    if stop == "cancelled":
        return "취소했어요."
    if not last.get("fixable", True):
        return f"PC에서는 고칠 수 없는 문제예요: {last['title']}"
    if stop == "guide" and last["status"] == "주의":
        return f"인터넷은 정상이에요. 참고: {last['title']}"
    if stop == "guide":
        return f"직접 확인이 필요해요: {last['title']}"
    return f"아직 해결하지 못했어요: {last['title']}"
