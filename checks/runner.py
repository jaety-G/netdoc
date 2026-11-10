"""검사 실행기: 기준 정보 수집 → C01~C10 병렬 실행 → 규칙 판정 → 기록 저장.

수집(collect)과 판정(judge)을 나눠 두었기 때문에
- live:   내 PC에서 실제 명령 실행 (Windows)
- replay: 저장된 runs/<run_id>/ 원자료로 판정만 다시 (기준값 조정 실험)
- sim:    checks/simulate.py의 고장 시나리오 원자료 (화면·AI 개발용, 어느 OS에서나)
세 방식이 같은 판정 코드를 쓴다.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import netdoc_paths
from gateway import Gateway

from . import (c01_adapter, c02_wifi, c03_ip, c04_gateway, c05_external, c06_dns, c07_web,
               c08_settings, c09_drops, c10_power, config)
from .models import Finding, error_finding

CHECKS = [c01_adapter, c02_wifi, c03_ip, c04_gateway, c05_external,
          c06_dns, c07_web, c08_settings, c09_drops, c10_power]


@dataclass
class Run:
    run_id: str
    mode: str                       # live / replay / sim
    started_at: str
    ended_at: str = ""
    duration_ms: int = 0
    findings: list[Finding] = field(default_factory=list)
    context: dict = field(default_factory=dict)
    raw_dir: str = ""
    audit: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def finding(self, check_id: str) -> Finding | None:
        return next((f for f in self.findings if f.id == check_id), None)

    def to_dict(self) -> dict:
        return {"run_id": self.run_id, "mode": self.mode, "started_at": self.started_at,
                "ended_at": self.ended_at, "duration_ms": self.duration_ms, "raw_dir": self.raw_dir,
                "notes": self.notes, "findings": [f.to_dict() for f in self.findings]}


class LiveEnv:
    """검사가 게이트웨이 명령을 부르는 통로. prefetch()로 기준 정보(context)가 필요 없는 명령을 미리 시작해 두면
    같은 명령·인자의 cmd()는 그 결과를 기다려 받는다 (끊김 기록 C09가 가장 오래 걸려서 맨 처음 시작)."""

    def __init__(self, gw: Gateway, pool: ThreadPoolExecutor | None = None):
        self.gw = gw
        self.pool = pool
        self._pre: dict = {}

    @staticmethod
    def _key(cmd_id: str, args: dict):
        return cmd_id, json.dumps(args, sort_keys=True, default=str)

    def prefetch(self, cmd_id: str, **args) -> None:
        if self.pool is not None:
            self._pre[self._key(cmd_id, args)] = self.pool.submit(self.gw.run, cmd_id, "rule", **args)

    def take(self, cmd_id: str, **args):
        """미리 시작해 둔 명령의 결과만 받는다 (시작 안 했으면 None, 새로 실행하지 않음)"""
        fut = self._pre.pop(self._key(cmd_id, args), None)
        if fut is None:
            return None
        try:
            return fut.result()
        except Exception:
            return None

    def cmd(self, cmd_id: str, **args):
        fut = self._pre.pop(self._key(cmd_id, args), None)
        if fut is not None:
            return fut.result()
        return self.gw.run(cmd_id, requester="rule", **args)


def _judge(check, raw: dict) -> Finding:
    if raw.get("collect_error"):
        return error_finding(check.ID, check.NAME, raw["collect_error"])
    try:
        return check.judge(raw)
    except Exception as e:  # 판정 코드 버그가 전체 진단을 멈추지 않게
        return error_finding(check.ID, check.NAME, f"판정 오류: {type(e).__name__}: {e}")


def _new_run_id() -> str:
    return datetime.now().strftime("run_%Y%m%d_%H%M%S")


def _save(run: Run, raws: dict[str, dict], runs_dir: Path) -> None:
    d = runs_dir / run.run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "context.json").write_text(json.dumps(run.context, ensure_ascii=False, indent=1), encoding="utf-8")
    for cid, raw in raws.items():
        (d / f"{cid}.json").write_text(json.dumps(raw, ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "findings.json").write_text(json.dumps(run.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    (d / "audit.json").write_text(json.dumps(run.audit, ensure_ascii=False, indent=1), encoding="utf-8")
    run.raw_dir = str(d)
    for f in run.findings:
        f.raw_ref = f"{run.run_id}/{f.id}.json"


def run_all(*, replay: str | Path | None = None, sim: str | None = None, save: bool = True,
            runs_dir: str | Path | None = None, gateway: Gateway | None = None,
            only: list[str] | None = None,
            progress: Callable[[Finding], None] | None = None, context: dict | None = None) -> Run:
    """검사 10개 실행. progress(finding)는 검사 하나가 끝날 때마다 불린다 (화면 실시간 표시용)."""
    t0 = time.perf_counter()
    runs_dir = Path(runs_dir) if runs_dir else netdoc_paths.RUNS_DIR
    checks = [c for c in CHECKS if not only or c.ID in only]
    mode = "replay" if replay else "sim" if sim else "live"
    run = Run(run_id=_new_run_id() + ("" if mode == "live" else f"_{mode}"), mode=mode,
              started_at=datetime.now().isoformat(timespec="seconds"))
    raws: dict[str, dict] = {}

    if mode in ("replay", "sim"):
        if replay:
            src = Path(replay)
            run.context = json.loads((src / "context.json").read_text(encoding="utf-8"))
            loaded = {c.ID: json.loads((src / f"{c.ID}.json").read_text(encoding="utf-8"))
                      for c in checks if (src / f"{c.ID}.json").exists()}
        else:
            from .simulate import scenario
            run.context, loaded = scenario(sim)
        for c in checks:
            raws[c.ID] = loaded.get(c.ID, {"collect_error": "원자료 없음"})
            f = _judge(c, raws[c.ID])
            run.findings.append(f)
            if progress:
                progress(f)
    else:
        gw = gateway or Gateway()
        pre = [p for c in checks for p in getattr(c, "PREFETCH", ())]
        pre_pool = ThreadPoolExecutor(max_workers=max(1, len(pre)))     # 미리 시작하는 명령은 전부 동시에
        env = LiveEnv(gw, pre_pool)
        for c in checks:  # 기준 정보 없이 돌릴 수 있는 명령은 기준 정보 수집과 동시에 시작
            for cmd_id, args in getattr(c, "PREFETCH", ()):
                env.prefetch(cmd_id, **args)
        try:
            # context를 받으면 다시 모으지 않음 (속도 모드가 측정마다 와이파이 상태만 볼 때: 기준 정보 수집 약 10초 절약)
            ctx = context if context is not None else (gw.run("context").data or {})
        except Exception as e:
            ctx = {"ctx_error": f"기준 정보 수집 실패: {e}"}
        run.context = ctx
        if ctx.get("is_admin") is False:
            run.notes.append("관리자 권한이 아님: 일부 설정(절전·방화벽)을 못 읽을 수 있음")

        def task(c):
            t = time.perf_counter()
            try:
                raw = c.collect(env, ctx)
            except Exception as e:
                raw = {"collect_error": f"{type(e).__name__}: {e}"}
            f = _judge(c, raw)
            f.duration_ms = int((time.perf_counter() - t) * 1000)
            return c.ID, raw, f

        results: dict[str, Finding] = {}
        with ThreadPoolExecutor(max_workers=config.MAX_WORKERS) as ex:
            futs = [ex.submit(task, c) for c in checks]
            for fut in as_completed(futs):
                cid, raw, f = fut.result()
                raws[cid], results[cid] = raw, f
                if progress:
                    progress(f)
        pre_pool.shutdown(wait=True)
        run.findings = [results[c.ID] for c in checks]
        run.audit = gw.audit

    run.ended_at = datetime.now().isoformat(timespec="seconds")
    run.duration_ms = int((time.perf_counter() - t0) * 1000)
    if save:
        _save(run, raws, runs_dir)
    return run
