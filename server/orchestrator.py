"""진단 오케스트레이터: 기본 검사 → 규칙 판정 → AI 진단 → 병합 → 저장.

화면은 이벤트를 차례로 받는다 (SSE):
  start → check ×10 → checks_done → rule → (ai_start → ai | ai_fail | ai_skip) → done
규칙 결과가 먼저 나가므로 AI가 느리거나 실패해도 화면은 바로 원인을 보여준다.
화면의 큰 진단명은 규칙 기준, 처방 후보는 AI가 성공하면 AI 선택(카탈로그 검증 후), 아니면 규칙 선택.
"""
from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path

from ai.netdoc import LLMUnavailable, OllamaClient, diagnose
from checks.diagnose import rule_diagnosis
from checks.models import Status
from checks.runner import CHECKS, run_all
from checks.simulate import SCENARIOS
from checks.summary import llm_text, overall
from prescriptions import engine
from storage import Store

SIM_DELAY_SEC = 0.25          # 시뮬레이션에서도 검사가 하나씩 끝나는 모습이 보이게
DEFAULT_LLM_SEC = 45          # 기록이 없을 때 AI 답변 예상 시간 (사전 테스트 40~50초)


class Busy(Exception):
    pass


class Job:
    def __init__(self, params: dict):
        self.id = uuid.uuid4().hex[:12]
        self.params = params
        self.events: list[dict] = []
        self.done = False
        self.run_id: str | None = None
        self.final: dict | None = None
        self._t0 = time.perf_counter()
        self._lock = threading.Lock()

    def emit(self, kind: str, data) -> None:
        with self._lock:
            self.events.append({"seq": len(self.events), "type": kind, "t_ms": self.elapsed_ms(), "data": data})

    def since(self, seq: int) -> list[dict]:
        with self._lock:
            return self.events[seq:]

    def elapsed_ms(self) -> int:
        return int((time.perf_counter() - self._t0) * 1000)


WORKAROUNDS = ("P19", "P22")   # 원인을 고치지 않고 우회하거나 전부 초기화하는 처방


def merge(rule: dict, ai: dict | None) -> dict:
    final = {
        "status": rule["status"], "title": rule["title"], "root_cause_check": rule["root_cause_check"],
        "cause": rule["cause"], "evidence": rule["evidence"], "consequences": rule["consequences"],
        "fixable": rule["fixable"], "prescriptions": rule["prescriptions"], "prescriptions_source": "rule",
        "explain": rule["explain"], "rule": rule, "ai": None,
    }
    if ai and ai.get("ok"):
        r = ai["result"]
        final["ai"] = r | {
            "warnings": ai.get("warnings", []), "duration_ms": ai.get("duration_ms"), "stats": ai.get("stats", {}),
            "attempts": ai.get("attempts"),
            "agree_root": r["root_cause_check"] == rule["root_cause_check"],
            "agree_rx": r["prescriptions"] == rule["prescriptions"],
        }
        agree = r["root_cause_check"] == rule["root_cause_check"]
        # 판정은 규칙: AI가 다른 원인을 짚으면 규칙 처방을 쓰고 AI 처방은 고를 수 있게만 보여 준다
        # 원인이 다르면 AI 처방은 자동으로 고르지 않는다 (실제 검증 3차 F10: 정상 PC에서 규칙은 처방 없음,
        # AI가 다른 원인(느린 DNS)을 짚고 P22 초기화를 골라 그대로 적용됐음)
        if agree and (r["prescriptions"] or not rule["prescriptions"]):
            # 원인이 같으면 AI 처방을 쓰되, AI가 빠뜨린 규칙 처방은 뒤에 붙인다 (실제 검증 F01: AI가 P02만 고름)
            merged = list(r["prescriptions"]) + [p for p in rule["prescriptions"] if p not in r["prescriptions"]]
            # 임시방편(공용 DNS·전체 초기화)은 설정을 바로잡는 처방 뒤로 (실제 검증 F24: AI가 P19만 골라 P01이 안 돌았음)
            merged = [p for p in merged if p not in WORKAROUNDS] + [p for p in merged if p in WORKAROUNDS]
            final["prescriptions"] = merged[:3]
            final["prescriptions_source"] = "ai"
            final["fixable"] = r["fixable"] or rule["fixable"]
        final["ai_prescriptions"] = r["prescriptions"]
        # AI 처방이 검증에서 모두 빠졌는데 규칙은 처방이 있으면 규칙 처방을 쓴다 (실제 검증 F05 사례)
        final["explain"] = r["explain"] or rule["explain"]
    return final


class Orchestrator:
    def __init__(self, store: Store, llm: OllamaClient | None = None, runs_dir: str | Path | None = None):
        self.store = store
        self.llm = llm or OllamaClient()
        self.runs_dir = runs_dir
        self.jobs: dict[str, Job] = {}
        self.current: Job | None = None
        self._lock = threading.Lock()
        self._ai = {"state": "unknown", "detail": "", "warm_sec": None}
        self.sessions: dict[str, dict] = {}     # 이번 실행에서 진단한 기록 (처방은 여기 있는 진단에만)
        self.version = ""

    # ---------------------------------------------------------- AI 상태
    def ai_status(self, refresh: bool = True) -> dict:
        if refresh and self._ai["state"] != "warming":
            a = self.llm.available()
            if not a["running"]:
                self._ai.update(state="off", detail="Ollama가 실행 중이 아님. 규칙 판정만 사용")
            elif not a["model"]:
                self._ai.update(state="no_model", detail=a["error"])
            elif self._ai["state"] in ("unknown", "off", "no_model", "error"):
                self._ai.update(state="cold", detail="모델 있음, 아직 예열 전")
        return dict(self._ai)

    def warmup_async(self) -> None:
        def work():
            st = self.ai_status()
            if st["state"] not in ("cold", "ready"):
                return
            try:
                self._ai.update(state="warming", detail="AI 지시문 확인 중")
                r = self.llm.sync_model()
                if r == "updated":
                    self._ai["detail"] = "AI 지시문을 새 버전으로 갱신함"
            except Exception as e:
                self._ai.update(detail=f"AI 지시문 갱신 실패(이전 버전으로 진단): {e}")
            self._ai.update(state="warming", detail="모델을 메모리에 올리는 중")
            try:
                sec = self.llm.warmup()
                self._ai.update(state="ready", detail="준비됨", warm_sec=round(sec, 1))
            except Exception as e:
                self._ai.update(state="error", detail=f"예열 실패: {e}")
        threading.Thread(target=work, name="llm-warmup", daemon=True).start()

    def llm_estimate_sec(self) -> int:
        ms = self.store.recent_llm_ms()
        return round(sum(ms) / len(ms) / 1000) if ms else DEFAULT_LLM_SEC

    # ---------------------------------------------------------- 진단
    def start(self, mode: str = "live", sim: str | None = None, use_llm: bool = True) -> Job:
        if mode == "sim" and (not sim or sim.upper() not in SCENARIOS):
            raise ValueError(f"시나리오를 골라야 함: {', '.join(SCENARIOS)}")
        if mode not in ("live", "sim"):
            raise ValueError(f"모드 오류: {mode}")
        with self._lock:
            if self.current and not self.current.done:
                raise Busy(self.current.id)
            job = Job({"mode": mode, "sim": sim.upper() if sim else None, "use_llm": use_llm})
            self.jobs[job.id] = job
            self.current = job
        threading.Thread(target=self._work, args=(job,), name=f"job-{job.id}", daemon=True).start()
        return job

    # ---------------------------------------------------------- 처방
    def start_apply(self, run_id: str, rx_ids: list[str], *, backend=None) -> Job:
        sess = self.sessions.get(run_id)
        if not sess:
            raise ValueError("이번 실행에서 진단한 기록에만 처방을 적용할 수 있습니다. 다시 진단해 주세요")
        if sess["applied"]:
            raise ValueError("이미 처방을 적용한 진단입니다. 다시 진단한 뒤 적용해 주세요")
        final = sess["final"]
        proposed = (set(final.get("prescriptions") or []) | set((final.get("rule") or {}).get("prescriptions") or [])
                    | set(final.get("ai_prescriptions") or []))
        rx_ids = [r for r in dict.fromkeys(rx_ids)]
        extra = [r for r in rx_ids if r not in proposed]
        if not rx_ids:
            raise ValueError("적용할 처방을 하나 이상 고르세요")
        if extra:
            raise ValueError(f"진단에서 제안하지 않은 처방은 적용할 수 없습니다: {', '.join(extra)}")
        with self._lock:
            if self.current and not self.current.done:
                raise Busy(self.current.id)
            job = Job({"kind": "apply", "run_id": run_id, "rx": rx_ids})
            self.jobs[job.id] = job
            self.current = job
            sess["applied"] = True
        if backend is None:
            backend = (engine.SimBackend(sess["sim"]) if sess["mode"] == "sim"
                       else engine.LiveBackend(sess["run"].context))
        threading.Thread(target=self._apply_work, args=(job, sess, backend), name=f"apply-{job.id}",
                         daemon=True).start()
        return job

    def _apply_work(self, job: Job, sess: dict, backend) -> None:
        try:
            run = sess["run"]
            out = engine.execute(job.params["rx"], run_id=run.run_id, findings=run.findings, final=sess["final"],
                                 backend=backend, emit=job.emit, store=self.store,
                                 chosen_by=engine.chosen_by_map(sess["final"]), version=self.version)
            after = out["after_run"]
            ad = out["compare"]["after"]["diagnosis"]
            if out["compare"].get("rechecked"):
                self.sessions[after.run_id] = {"run": after, "final": ad | {"rule": ad, "ai": None,
                                                                             "prescriptions_source": "rule"},
                                               "mode": sess["mode"], "sim": sess["sim"], "applied": False}
            job.emit("done", {"kind": "apply", "steps": out["steps"], "compare": out["compare"],
                              "after_run_id": after.run_id, "total_ms": job.elapsed_ms()})
        except Exception as e:
            job.emit("failed", {"message": f"{type(e).__name__}: {e}"})
        finally:
            job.done = True

    def _work(self, job: Job) -> None:
        p = job.params
        try:
            job.emit("start", {"mode": p["mode"], "sim": p["sim"], "use_llm": p["use_llm"],
                               "checks": [{"id": c.ID, "name": c.NAME} for c in CHECKS]})

            def progress(f):
                if p["mode"] == "sim":
                    time.sleep(SIM_DELAY_SEC)
                job.emit("check", f.to_dict())

            run = run_all(sim=p["sim"] if p["mode"] == "sim" else None, progress=progress, runs_dir=self.runs_dir)
            job.run_id = run.run_id
            ov = overall(run.findings)
            self.store.save_run(run, ov.value)
            job.emit("checks_done", {"run_id": run.run_id, "duration_ms": run.duration_ms, "overall": ov.value,
                                     "notes": run.notes, "llm_input": llm_text(run.findings)})

            rule = rule_diagnosis(run.findings)
            self.store.save_diagnosis(run.run_id, "rule", result=rule)
            job.emit("rule", rule)

            ai = None
            if not p["use_llm"]:
                job.emit("ai_skip", {"reason": "AI 진단을 끈 상태 (규칙만)"})
            elif ov == Status.NORMAL:
                job.emit("ai_skip", {"reason": "모든 검사가 정상이라 AI 진단을 생략"})
            else:
                st = self.ai_status()
                if st["state"] in ("off", "no_model"):
                    job.emit("ai_fail", {"error": st["detail"], "attempts": 0})
                else:
                    job.emit("ai_start", {"estimate_sec": self.llm_estimate_sec(), "warm": st["state"] == "ready"})
                    try:
                        ai = diagnose(run.findings, self.llm)
                    except LLMUnavailable as e:
                        ai = {"ok": False, "error": str(e), "attempts": 1, "duration_ms": 0}
                    self.store.save_diagnosis(
                        run.run_id, "llm", ok=ai["ok"], result=ai.get("result"), warnings=ai.get("warnings"),
                        errors=ai.get("errors"), raw_text=ai.get("raw", ""), attempts=ai.get("attempts", 0),
                        duration_ms=ai.get("duration_ms", 0), model=self.llm.model, stats=ai.get("stats"))
                    if ai["ok"]:
                        self._ai.update(state="ready", detail="준비됨")
                        job.emit("ai", {k: ai.get(k) for k in ("result", "warnings", "attempts", "errors",
                                                                "duration_ms", "stats")})
                    else:
                        job.emit("ai_fail", {"error": ai.get("error"), "errors": ai.get("errors", []),
                                             "attempts": ai.get("attempts")})

            final = merge(rule, ai)
            self.store.save_diagnosis(run.run_id, "final", result=final, rule_only=final["ai"] is None)
            job.final = final
            self.sessions[run.run_id] = {"run": run, "final": final, "mode": p["mode"], "sim": p["sim"],
                                         "applied": False}
            job.emit("done", final | {"run_id": run.run_id, "total_ms": job.elapsed_ms()})
        except Exception as e:
            job.emit("failed", {"message": f"{type(e).__name__}: {e}"})
        finally:
            job.done = True
