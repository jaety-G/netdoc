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

import netdoc_cancel
from netdoc_cancel import JobCancelled

from ai.netdoc import Cancelled, LLMUnavailable, OllamaClient, diagnose
from gateway import Gateway
from checks.diagnose import rule_diagnosis
from checks.models import Status
from checks.runner import CHECKS, run_all
from checks.simulate import SCENARIOS
from checks.summary import llm_text, overall
from modes.repair import run_repair
from modes import speed as speed_mode
from prescriptions import engine
from storage import Store

SIM_DELAY_SEC = 0.25          # 시뮬레이션에서도 검사가 하나씩 끝나는 모습이 보이게
DEFAULT_LLM_SEC = 45          # 기록이 없을 때 AI 답변 예상 시간 (사전 테스트 40~50초)
CONFIRM_WAIT_SEC = 120        # 자동 모드에서 P22·P23 허락을 기다리는 시간. 답이 없으면 '안 함'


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
        self._asks: dict[str, dict] = {}
        self.net_lock = threading.Lock()     # 설정을 바꾸는 처방과 AI 추가 검사가 겹치지 않게
        self.symptom: dict | None = None     # 한 줄 증상을 AI가 읽은 결과
        self.cancel_ev = threading.Event()   # 화면의 취소 버튼 (netdoc_cancel)
        self.changing = False                # 설정을 바꾸기 시작했는지: 그 뒤로는 끊지 않고 처방 사이에서 멈춤
        self._cancel_raised = False

    CHANGE_EVENTS = ("apply_start", "speed_try", "roam_try", "school_fix", "rx")
    NO_RAISE = ("done", "failed", "cancelled", "cancel_request")

    def cancel(self) -> dict:
        """취소 요청: 기다리는 확인 요청은 '하지 않기'로 답하고, 작업은 안전한 지점에서 멈춘다"""
        self.cancel_ev.set()
        for a in list(self._asks.values()):
            a["answer"] = False
            a["event"].set()
        self.emit("cancel_request", {"changing": self.changing})
        return {"ok": True, "changing": self.changing, "done": self.done}

    def ask(self, key: str, payload: dict, timeout: float = CONFIRM_WAIT_SEC) -> bool:
        """화면에 확인을 요청하고 답을 기다린다. 답이 없으면 False (사람이 없으면 위험한 일은 하지 않음)."""
        ev = threading.Event()
        self._asks[key] = {"event": ev, "answer": None}
        self.emit("confirm_request", payload | {"key": key, "timeout_sec": timeout})
        ev.wait(timeout)
        a = self._asks.pop(key, {}).get("answer")
        return a is True

    def answer(self, key: str, yes: bool) -> bool:
        a = self._asks.get(key)
        if not a:
            return False
        a["answer"] = bool(yes)
        a["event"].set()
        return True

    def emit(self, kind: str, data) -> None:
        if kind in self.CHANGE_EVENTS:
            self.changing = True
        if (self.cancel_ev.is_set() and not self.changing and not self._cancel_raised
                and kind not in self.NO_RAISE):
            self._cancel_raised = True       # 한 번만: 뒷정리(finally)에서 내는 이벤트는 그대로 기록
            raise JobCancelled()
        if kind == "done" and isinstance(data, dict):
            data = data | {"cancelled": self.cancel_ev.is_set()}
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
            if a.get("external"):
                loc = a.get("local") or {}
                self._ai.update(state="ready", source="gemini",
                                detail="외부 AI(Gemini) 사용 · 인터넷이 안 되면 로컬 AI"
                                       + ("" if loc.get("running") and loc.get("model") else " (로컬 AI는 지금 없음)"))
                return dict(self._ai)
            self._ai.pop("source", None)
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
            if st.get("source") == "gemini":
                # 외부 AI를 쓰는 중: 로컬 AI는 인터넷이 끊길 때를 위해 조용히 준비만 (상태 표시는 그대로)
                try:
                    self.llm.sync_model()
                    self.llm.warmup()
                except Exception:
                    pass
                return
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

    # ---------------------------------------------------------- 자동 모드 (버튼 하나 = 승인)
    def start_auto(self, mode: str = "A", run_mode: str = "live", sim: str | None = None, use_llm: bool = True,
                   *, backend=None, symptom: str = "") -> Job:
        symptom = " ".join(str(symptom or "").split())[:120]
        if mode not in ("A", "B", "S", "D", "auto"):
            raise ValueError(f"없는 자동 모드: {mode} (A 연결 복구, B 속도 개선, S 안양대 사이트, auto 증상으로 고르기, D 더 좋은 공유기로 (실험))")
        if mode == "auto" and not symptom:
            raise ValueError("증상을 한 줄로 적어 주세요")
        if run_mode == "sim" and (not sim or sim.upper() not in SCENARIOS):
            raise ValueError(f"시나리오를 골라야 함: {', '.join(SCENARIOS)}")
        if run_mode not in ("live", "sim"):
            raise ValueError(f"모드 오류: {run_mode}")
        with self._lock:
            if self.current and not self.current.done:
                raise Busy(self.current.id)
            job = Job({"kind": "auto", "auto": mode, "mode": run_mode, "sim": sim.upper() if sim else None,
                       "use_llm": use_llm, "symptom": symptom})
            self.jobs[job.id] = job
            self.current = job
        threading.Thread(target=self._auto_work, args=(job, backend), name=f"auto-{job.id}", daemon=True).start()
        return job

    def cancel(self, job_id: str) -> dict | None:
        job = self.jobs.get(job_id)
        if job is None:
            return None
        if job.done:
            return {"ok": False, "changing": False, "done": True}
        return job.cancel()

    def answer(self, job_id: str, key: str, yes: bool) -> bool:
        job = self.jobs.get(job_id)
        return bool(job and job.answer(key, yes))

    PROBE_STAGES = 3      # AI 정밀 진단: 처음 고른 검사 + 결과를 보고 이어서 고르기 최대 2번

    @staticmethod
    def _sym_text(job: Job) -> str:
        s = job.params.get("symptom")
        return f"\n[사용자가 말한 증상]\n{s}" if s else ""

    def _deep(self, job: Job, findings, history, run, cancel=None) -> str:
        """AI 정밀 진단 1단계: AI가 원인 후보를 세우고 추가 검사(읽기 전용)를 골라 실행. 결과를 보고 더 볼 검사를
        이어서 고르거나 멈춘다 (최대 PROBE_STAGES단계). 결과 글을 돌려준다."""
        from ai.netdoc import history_text, plan_followup, plan_probes
        from checks.simulate import probe_runner
        from modes import probe
        if not hasattr(self.llm, "chat_custom"):
            return ""

        def check():
            if cancel is not None and cancel.is_set():
                raise Cancelled()
        job.emit("auto_probe_start", {})
        base = llm_text(findings) + self._sym_text(job) + history_text(history)
        plan = plan_probes(base, probe.catalog_text(), list(probe.PROBES), self.llm, cancel=cancel)
        check()
        forced = [i for i in ((job.symptom or {}).get("probes") or []) if i in probe.PROBES]
        if not plan and not forced:
            job.emit("auto_probe_plan", {"ok": False})
            return ""
        plan = plan or {"hypotheses": [], "probes": [], "why": "말씀하신 증상에 맞춰 고른 검사"}
        plan["probes"] = list(dict.fromkeys(forced + plan["probes"]))[:probe.MAX_PROBES]
        job.emit("auto_probe_plan", {"ok": True, **plan, "names": [probe.PROBES[i][0] for i in plan["probes"]]})
        if job.params["mode"] == "sim":
            runner = probe_runner(job.params["sim"])
        else:
            gw = Gateway()
            runner = lambda cmd, **a: gw.run(cmd, requester="ai", **a).data   # noqa: E731  감사 기록에 'AI가 요청'
        by_id, ctx = {f.id: f for f in findings}, getattr(run, "context", {}) or {}
        results: list[dict] = []
        ids = plan["probes"]
        hyp = "\n[원인 후보]\n" + "\n".join(f"- {h}" for h in plan.get("hypotheses") or []) if plan.get("hypotheses") else ""
        for stage in range(1, self.PROBE_STAGES + 1):
            with job.net_lock:            # 처방(재연결 등)이 도는 중이면 끝날 때까지 기다렸다가 검사
                check()
                res = probe.run_probes(ids, runner, by_id, ctx, prior=results)
            results += res
            job.emit("auto_probe", {"stage": stage, "results": [{k: r[k] for k in ("id", "name", "text")} for r in res]})
            after = rule_diagnosis(findings)
            if stage == self.PROBE_STAGES or (after.get("sure") and after["status"] != "정상"):
                break                     # 확실한 사실이 나왔으면 규칙이 정한다
            left = [i for i in probe.PROBES if i not in {r["id"] for r in results}]
            nxt = plan_followup(base + hyp + probe.results_text(results), probe.catalog_text(left), left, self.llm,
                                cancel=cancel)
            check()
            if not nxt or nxt["done"]:
                job.emit("auto_probe_followup", {"stage": stage + 1, "done": True, "finding": (nxt or {}).get("finding", "")})
                break
            job.emit("auto_probe_followup", {"stage": stage + 1, "done": False, "probes": nxt["probes"],
                                             "names": [probe.PROBES[i][0] for i in nxt["probes"]],
                                             "finding": nxt["finding"]})
            ids = nxt["probes"]
        return probe.results_text(results)

    def _ai_fn(self, job: Job, run=None):
        """자동 모드에 넘길 AI 함수. AI를 끄거나 Ollama가 없으면 None (규칙만).
        첫 AI 판단 때 한 번만 정밀 진단(추가 검사)을 한다 (AI 한 번에 약 40초).
        cancel을 받으면 규칙 처방이 먼저 고쳤을 때 멈출 수 있다 (자동 모드가 AI를 미리 돌려 둘 때)."""
        from ai.netdoc import history_text, write_guide
        if not job.params["use_llm"] or self.ai_status()["state"] in ("off", "no_model"):
            return None
        st = {"probed": False, "extra": ""}

        def fn(findings, history, cancel=None):
            extra = ""
            if not st["probed"]:
                st["probed"] = True
                try:
                    extra = self._deep(job, findings, history, run, cancel=cancel)
                    st["extra"] = extra
                except Cancelled:
                    return {"ok": False, "cancelled": True, "error": "규칙 처방으로 해결되어 AI 판단을 멈춤"}
                except Exception as e:  # 추가 검사가 실패해도 기본 검사만으로 판단
                    job.emit("auto_probe_plan", {"ok": False, "error": f"{type(e).__name__}: {e}"})
                # 추가 검사가 확실한 사실을 찾아 규칙 진단이 '확정'이 되면 그것으로 정한다 (판정은 규칙, AI는 무엇을 볼지)
                # 두 번째 AI 판단(약 40~150초)을 건너뛴다. 실제 PC 11/8 F28: AI가 방화벽 증거를 두고 MTU로 오판했음
                after = rule_diagnosis(findings)
                if extra and after.get("sure") and after["status"] != "정상":
                    job.emit("auto_probe_decided", {"title": after["title"], "cause": after["cause"],
                                                    "prescriptions": after["prescriptions"]})
                    return {"ok": True, "result": after | {"source": "probe"}, "warnings": [], "attempts": 0}
            try:
                ai = diagnose(findings, self.llm, history=history, extra=self._sym_text(job) + extra, cancel=cancel)
            except LLMUnavailable as e:
                ai = {"ok": False, "error": str(e), "attempts": 1, "duration_ms": 0}
            if ai.get("cancelled"):
                return ai
            self.store.save_diagnosis(job.run_id or "", "llm", ok=ai["ok"], result=ai.get("result"),
                                      warnings=ai.get("warnings"), errors=ai.get("errors"), raw_text=ai.get("raw", ""),
                                      attempts=ai.get("attempts", 0), duration_ms=ai.get("duration_ms", 0),
                                      model=self.llm.model, stats=ai.get("stats"))
            if ai["ok"]:
                self._ai.update(state="ready", detail="준비됨")
            return ai

        def guide(findings, diag, history):
            """처방이 없는 원인: AI가 사용자용 안내(원인·근거·직접 고치는 단계)를 쓴다"""
            if not hasattr(self.llm, "chat_custom"):
                return None
            return write_guide(llm_text(findings) + self._sym_text(job) + st["extra"] + history_text(history),
                               diag, self.llm)
        fn.cancellable = True
        fn.guide = guide
        return fn

    def _school_work(self, job: Job, run, backend=None) -> None:
        """안양대 모드: (내 연결이 끊겼으면 연결 복구 먼저) → 학교 사이트·바깥 사이트 비교 → 학교 주소만 못 찾으면 공용 DNS
        → AI가 결과를 보고 할 일을 씀 (학교 서버 장애면 이 PC에서 할 수 있는 것과 없는 것)"""
        from checks.simulate import probe_runner
        from modes import school
        p = job.params
        sim = p["mode"] == "sim"
        if backend is None:
            backend = engine.SimBackend(p["sim"], delay=engine.SIM_DELAY) if sim else engine.LiveBackend(run.context)
        if sim:
            get_runner = lambda: probe_runner("F10" if getattr(backend, "fixed", False) else p["sim"])   # noqa: E731
        else:
            gw = Gateway()
            get_runner = lambda: (lambda cmd, **a: gw.run(cmd, requester="rule", **a).data)                 # noqa: E731
        rep_a, last = None, run
        first = rule_diagnosis(run.findings)
        web_dead = any(f.id == "C07" and f.status.value in ("problem", "error") for f in run.findings)
        if first["status"] == "문제" and web_dead:
            # 바깥 사이트도 안 되면 학교 문제가 아니라 내 연결 문제: 연결 복구(A)부터
            n = {"i": 0}

            def confirm(rx, why):
                n["i"] += 1
                return job.ask(f"{rx}-{n['i']}", {"rx": rx, "name": engine.CATALOG[rx].name, "why": why})
            ai_fn = self._ai_fn(job, run)
            rep_a = run_repair(run, backend=backend, emit=job.emit, ai_fn=ai_fn, confirm=confirm, store=self.store,
                               version=self.version, guide_fn=getattr(ai_fn, "guide", None), net_lock=job.net_lock)
            last = rep_a.pop("last_run")
        srep = school.run_school(last.findings, get_runner=get_runner, backend=backend, emit=job.emit)
        v = srep["after"]
        # AI가 비교 결과를 보고 사용자가 할 일을 씀 (학교 서버 쪽 문제는 넷닥이 고칠 수 없으니 무엇을 하면 되는지)
        if v["kind"] not in ("all_ok",) and not (srep.get("fix") or {}).get("result") == "kept" \
                and p["use_llm"] and self.ai_status()["state"] not in ("off", "no_model") and hasattr(self.llm, "chat_custom"):
            from ai.netdoc import write_guide
            job.emit("auto_guide_start", {"title": v["title"]})
            try:
                g = write_guide(llm_text(last.findings) + self._sym_text(job) + "\n[안양대 사이트 비교]\n" + school.text(v),
                                {"title": v["title"], "cause": v["cause"]}, self.llm)
            except Exception:
                g = None
            if g:
                g["model"] = getattr(self.llm, "model", "")
                srep["ai_guide"] = g
                job.emit("auto_guide", g)
        rep = {"repair": rep_a, "speed": None, "mode": "S", "school": srep}
        if last.run_id != run.run_id:
            d = rule_diagnosis(last.findings)
            self.sessions[last.run_id] = {"run": last, "final": d | {"rule": d, "ai": None, "prescriptions_source": "rule"},
                                          "mode": p["mode"], "sim": p["sim"], "applied": False}
        job.final = rep
        self._save_auto(job, rep)
        job.emit("done", {"kind": "auto", "report": rep, "run_id": last.run_id, "total_ms": job.elapsed_ms()})

    # ---------------------------------------------------------- 캠퍼스 와이파이 지도
    def start_campus(self, kind: str, place: str = "", run_mode: str = "live", sim: str | None = None,
                     use_llm: bool = True, *, backend=None) -> Job:
        """kind: record(여기 기록) / recommend(잘 터지는 곳 찾기)"""
        place = " ".join(str(place or "").split())[:40]
        if kind not in ("record", "recommend"):
            raise ValueError("record 또는 recommend")
        if kind == "record" and not place:
            raise ValueError("장소 이름을 적어 주세요 (예: 아리관 3층 열람실)")
        if run_mode == "sim" and (not sim or sim.upper() not in SCENARIOS):
            raise ValueError(f"시나리오를 골라야 함: {', '.join(SCENARIOS)}")
        with self._lock:
            if self.current and not self.current.done:
                raise Busy(self.current.id)
            job = Job({"kind": "campus", "campus": kind, "place": place, "mode": run_mode,
                       "sim": sim.upper() if sim else None, "use_llm": use_llm})
            self.jobs[job.id] = job
            self.current = job
        threading.Thread(target=self._campus_work, args=(job, backend), name=f"campus-{job.id}", daemon=True).start()
        return job

    def _campus_work(self, job: Job, backend=None) -> None:
        from modes import apinfo, campus, roam
        p = job.params
        netdoc_cancel.bind(job.cancel_ev)
        try:
            job.emit("start", {"mode": p["mode"], "sim": p["sim"], "campus": p["campus"], "place": p["place"]})
            sim = p["mode"] == "sim"
            run = run_all(sim=p["sim"], only=["C02"], save=False) if sim else run_all(only=["C02"], save=False,
                                                                                      gateway=Gateway())
            if backend is None:
                backend = roam.SimRoamBackend(p["sim"]) if sim else roam.LiveRoamBackend(run.context)
            job.emit("campus_scan", {})
            scan = backend.scan(ies=True)            # 공유기가 알리는 이름도 받음 (modes/apinfo.py)
            c2 = run.findings[0].metrics if run.findings else {}
            cur = {"ssid": c2.get("ssid"), "bssid": str(c2.get("bssid") or "").lower(), "quality": c2.get("signal")}
            pending = ([{"place": p["place"], "bssid": cur["bssid"], "created_at": "9999"}]
                       if p["campus"] == "record" and cur["bssid"] else [])
            names = apinfo.labels(self.store.places() + pending)
            near = campus.nearby(scan, cur["bssid"], names=names)
            me = next((a for a in near if a["current"]), {})
            job.emit("campus_ap", {"ssid": cur["ssid"], "bssid": cur["bssid"], "label": me.get("label"),
                                   "band": me.get("band"), "channel": me.get("channel"),
                                   "quality": cur["quality"], "aps": len(campus.fingerprint(scan))})
            if p["campus"] == "record":
                job.emit("campus_measure", {})
                m = backend.measure(False) if c2.get("connected") else {}
                rec = campus.make_record(p["place"], scan, cur, m)
                rec["id"] = self.store.save_place(rec)
                n = sum(1 for r in self.store.places() if r["place"] == rec["place"])
                rep = {"campus": "record", "record": {k: v for k, v in rec.items() if k not in ("fingerprint", "aps_info")},
                       "place_records": n, "total": len(self.store.places()),
                       "label": me.get("label"),
                       "nearby": campus.connectable(campus.nearby(scan, cur["bssid"], limit=0, names=names))}
            else:
                llm = self.llm if p["use_llm"] and self.ai_status()["state"] not in ("off", "no_model") else None
                if llm is not None:
                    job.emit("campus_ai_start", {})
                rep = {"campus": "recommend"} | campus.recommend(scan, self.store.places(), llm, emit=job.emit)
            job.final = rep
            job.emit("done", {"kind": "campus", "report": rep, "total_ms": job.elapsed_ms()})
        except JobCancelled:
            job.emit("cancelled", {"changing": job.changing})
        except Exception as e:
            job.emit("failed", {"message": f"{type(e).__name__}: {e}"})
        finally:
            job.done = True

    def _read_symptom_async(self, job: Job):
        """한 줄 증상을 AI가 읽어 A/B와 먼저 볼 추가 검사를 고른다 (검사 10가지와 동시에, AI가 없으면 낱말 규칙)"""
        text = job.params.get("symptom")
        if not text:
            return None
        from ai.netdoc import read_symptom
        from modes import probe
        llm = self.llm if job.params["use_llm"] and self.ai_status()["state"] not in ("off", "no_model") else None
        job.emit("auto_symptom_start", {"text": text, "ai": llm is not None})

        def work():
            try:
                job.symptom = read_symptom(text, probe.catalog_text(), list(probe.PROBES), llm)
            except Exception:  # 읽기가 실패해도 낱말 규칙으로
                from ai.netdoc import symptom_fallback
                job.symptom = symptom_fallback(text)
        th = threading.Thread(target=work, daemon=True)
        th.start()
        return th

    def _apply_symptom(self, job: Job, run) -> None:
        from ai.netdoc import symptom_fallback
        p = job.params
        sym = job.symptom or symptom_fallback(p["symptom"])
        job.symptom = sym
        mode = sym["mode"]
        # 검사에서 고장이 나왔으면 '느려요'라고 해도 연결 복구부터 (B도 고장이 있으면 A부터 하지만, 화면 단계를 맞추려고)
        if mode == "B" and rule_diagnosis(run.findings)["status"] == "문제":
            mode, why = "A", "검사에서 고장이 나와 연결 복구부터 해요"
        else:
            why = sym.get("why") or ""
        if p["auto"] == "auto":
            p["auto"] = mode
        job.emit("auto_symptom", {"text": p["symptom"], "mode": p["auto"], "why": why, "source": sym.get("source"),
                                  "probes": sym.get("probes") or [], "sites": sym.get("sites") or []})

    def _plan_fn(self, job: Job):
        from ai.netdoc import plan_speed
        if not job.params["use_llm"] or self.ai_status()["state"] in ("off", "no_model") \
                or not hasattr(self.llm, "chat_custom"):
            return None

        def fn(facts, cands):
            return plan_speed(speed_mode.facts_text(facts["base"], facts["bottlenecks"], facts["findings"]),
                              cands, self.llm)
        return fn

    def _auto_work(self, job: Job, backend=None) -> None:
        p = job.params
        netdoc_cancel.bind(job.cancel_ev)
        try:
            job.emit("start", {"mode": p["mode"], "sim": p["sim"], "use_llm": p["use_llm"], "auto": p["auto"],
                               "checks": [{"id": c.ID, "name": c.NAME} for c in CHECKS]})
            sym_th = self._read_symptom_async(job)       # 한 줄 증상: 검사와 동시에 AI가 읽음
            run = self._checks(job)
            if sym_th is not None:
                sym_th.join(timeout=150)
                self._apply_symptom(job, run)
            if p["auto"] == "S":       # 안양대 모드: 학교 사이트와 바깥 사이트 비교 (modes/school.py)
                self._school_work(job, run, backend)
                return
            if p["auto"] == "D":       # 실험 기능: 더 좋은 공유기로 옮기기 (modes/roam.py)
                from modes import roam
                if backend is None:
                    backend = (roam.SimRoamBackend(p["sim"], delay=engine.SIM_DELAY) if p["mode"] == "sim"
                               else roam.LiveRoamBackend(run.context))
                rep = {"repair": None, "speed": None, "mode": "D",
                       "roam": roam.run_roam(run.findings, backend=backend, emit=job.emit, store=self.store)}
                job.final = rep
                self._save_auto(job, rep)
                job.emit("done", {"kind": "auto", "report": rep, "run_id": run.run_id, "total_ms": job.elapsed_ms()})
                return
            if backend is None:
                if p["auto"] == "B":
                    backend = (speed_mode.SimSpeedBackend(p["sim"], delay=engine.SIM_DELAY) if p["mode"] == "sim"
                               else speed_mode.LiveSpeedBackend(run.context))
                else:
                    backend = engine.SimBackend(p["sim"]) if p["mode"] == "sim" else engine.LiveBackend(run.context)
            n = {"i": 0}

            def confirm(rx, why):
                n["i"] += 1
                return job.ask(f"{rx}-{n['i']}", {"rx": rx, "name": engine.CATALOG[rx].name, "why": why})

            first_rule = rule_diagnosis(run.findings)
            rep = None
            last = run
            # B를 눌렀어도 고장이 있으면 A(연결 복구)부터: 고장 난 채로 잰 속도는 의미가 없음.
            # 단, 웹은 되고 PC에서 고칠 처방도 없는 문제(학교망 외부 ping 손실 등)는 건너뛰고 바로 속도로
            # (실제 PC 11/9: 연결 복구 → 다른 공유기 3곳 우회 125초 → 속도 모드가 같은 공유기를 또 시도, 총 5분 33초)
            web_ok = all(f.status.value not in ("problem", "error") for f in run.findings if f.id == "C07")
            b_needs_repair = first_rule["status"] == "문제" and not (web_ok and first_rule.get("fixable") is False)
            if p["auto"] == "A" or (p["auto"] == "B" and b_needs_repair):
                ai_fn = self._ai_fn(job, run)
                rep = run_repair(run, backend=backend, emit=job.emit, ai_fn=ai_fn, confirm=confirm,
                                 store=self.store, version=self.version, guide_fn=getattr(ai_fn, "guide", None),
                                 net_lock=job.net_lock, symptom=p.get("symptom") or "")
                last = rep.pop("last_run")
                # PC 밖 문제라 못 고쳤으면 다른 공유기로 우회해 본다 (학교 실제 PC 11/9: 공유기만 바꿔 8.7 → 66Mbps)
                from modes import roam
                # B는 속도 모드가 다른 공유기를 직접 재 보므로, 인터넷이 아예 안 될 때만 우회
                last_web_ok = all(f.status.value not in ("problem", "error") for f in last.findings if f.id == "C07")
                if (roam.should_detour(rep, last.findings) and (p["auto"] == "A" or not last_web_ok)
                        and not netdoc_cancel.requested()):
                    rb = (roam.SimRoamBackend(p["sim"], delay=engine.SIM_DELAY) if p["mode"] == "sim"
                          else roam.LiveRoamBackend(last.context))
                    rep["detour"] = roam.detour(last.findings, backend=rb, emit=job.emit, store=self.store)
                    if rep["detour"].get("moved") and rep["detour"]["after"].get("works"):
                        rep["outcome"] = "detour"
                        rep["summary"] = rep["detour"]["summary"]
                        last = run_all(sim="F10" if p["mode"] == "sim" else None, save=False,
                                       gateway=None if p["mode"] == "sim" else Gateway())
            speed_rep = None
            if p["auto"] == "B" and not netdoc_cancel.requested():
                # 인터넷이 되는지는 웹 접속(C07)으로 본다. 외부 ping(C05) 손실만으로는 막지 않음
                # (학교 실제 PC 11/9: 8.8.8.8 ping 6% 손실로 건너뛰었지만 웹 정상, 다운로드 72Mbps)
                internet = all(f.status.value not in ("problem", "error") for f in last.findings if f.id == "C07")
                if internet:
                    tried_aps = set()
                    if rep and rep.get("detour"):        # 우회에서 이미 재 본 공유기는 속도 모드에서 다시 시도하지 않음
                        dt = rep["detour"]
                        tried_aps = {str(t["ap"].get("bssid") or "") for t in dt.get("trials", [])}
                        tried_aps.add(str(((dt.get("before") or {}).get("ap") or {}).get("bssid") or ""))
                    speed_rep = speed_mode.run_speed(last.findings, backend=backend, emit=job.emit, skip_aps=tried_aps,
                                                     plan_fn=self._plan_fn(job), store=self.store,
                                                     run_id=last.run_id)
                else:
                    job.emit("speed_skip", {"reason": "인터넷이 연결되지 않아 속도를 잴 수 없어요"})
            rep = {"repair": rep, "speed": speed_rep, "mode": p["auto"]}
            if last.run_id != run.run_id:
                d = rule_diagnosis(last.findings)
                self.sessions[last.run_id] = {"run": last, "final": d | {"rule": d, "ai": None,
                                                                          "prescriptions_source": "rule"},
                                              "mode": p["mode"], "sim": p["sim"], "applied": False}
            job.final = rep
            self._save_auto(job, rep)
            job.emit("done", {"kind": "auto", "report": rep, "run_id": last.run_id, "total_ms": job.elapsed_ms()})
        except JobCancelled:
            job.emit("cancelled", {"changing": job.changing})
        except Exception as e:
            job.emit("failed", {"message": f"{type(e).__name__}: {e}"})
        finally:
            job.done = True

    KEEP = ("auto_ai", "auto_probe_plan", "auto_probe", "auto_round", "auto_confirm", "speed_measure", "speed_plan",
            "speed_result", "speed_bottleneck", "speed_retry", "roam_start", "roam_measure", "roam_result",
            "roam_release", "auto_symptom", "school_compare", "school_fix", "auto_probe_followup", "auto_ai_bg", "auto_ai_cancel", "auto_guide",
            "failed", "cancel_request", "cancelled")

    def _save_auto(self, job: Job, rep: dict) -> None:
        """자동 모드 결과를 auto/auto_<시각>.json으로 (화면에서 돌린 것도 나중에 확인할 수 있게)"""
        import json
        import netdoc_paths
        try:
            d = netdoc_paths.DATA / "auto"
            d.mkdir(parents=True, exist_ok=True)
            ev = [{"type": e["type"], "t_ms": e["t_ms"], "data": e["data"]} for e in job.events if e["type"] in self.KEEP]
            (d / f"auto_{time.strftime('%Y%m%d_%H%M%S')}_{job.params['mode']}.json").write_text(
                json.dumps(rep | {"events": ev, "total_ms": job.elapsed_ms()}, ensure_ascii=False, indent=1, default=str),
                encoding="utf-8")
        except Exception:
            pass     # 기록 저장 실패가 결과를 막지 않게

    def _checks(self, job: Job):
        p = job.params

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
        return run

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
        netdoc_cancel.bind(job.cancel_ev)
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
        except JobCancelled:
            job.emit("cancelled", {"changing": job.changing})
        except Exception as e:
            job.emit("failed", {"message": f"{type(e).__name__}: {e}"})
        finally:
            job.done = True

    def _work(self, job: Job) -> None:
        p = job.params
        netdoc_cancel.bind(job.cancel_ev)
        try:
            job.emit("start", {"mode": p["mode"], "sim": p["sim"], "use_llm": p["use_llm"],
                               "checks": [{"id": c.ID, "name": c.NAME} for c in CHECKS]})
            run = self._checks(job)
            ov = overall(run.findings)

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
        except JobCancelled:
            job.emit("cancelled", {"changing": job.changing})
        except Exception as e:
            job.emit("failed", {"message": f"{type(e).__name__}: {e}"})
        finally:
            job.done = True
