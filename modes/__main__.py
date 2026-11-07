"""자동 모드 명령줄 (화면 개편 전 실제 PC 확인용).

  python -m modes A              연결 복구 (관리자 권한)
  python -m modes B              속도 개선 (관리자 권한, 외부 다운로드 사용)
  python -m modes A --sim F01    시뮬레이션
  python -m modes B --no-ai      AI 없이 규칙만
  python -m modes A --sim F07 --no-fix   시뮬레이션에서 어떤 처방도 안 듣게 → 실제 AI가 실패 기록을 보고 다시 추론하는지 확인
결과 전체는 NetDoc_data\\auto\\auto_<시각>.json 에 저장된다.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import netdoc_paths
from storage import Store


def _line(kind: str, d) -> str | None:
    if kind == "check":
        return f"  검사 {d['id']} {d['name']}: {d.get('status')} {d.get('summary', '')}"
    if kind == "checks_done":
        return f"검사 끝 ({d['duration_ms'] / 1000:.1f}초), 종합 {d['overall']}"
    if kind == "auto_ai_start":
        return f"[{d['round']}라운드] AI 추론 중… ({d['why']})"
    if kind == "auto_ai":
        r = d.get("result") or {}
        return f"  AI: {'성공' if d['ok'] else '실패 ' + str(d.get('error'))} {r.get('title', '')} → {', '.join(r.get('prescriptions') or [])}"
    if kind == "auto_round":
        return f"[{d['round']}라운드] {d['title']} ({'AI' if d['source'] == 'ai' else '규칙'}) → 적용: {', '.join(d['plan'])}"
    if kind == "rx" and d.get("phase") == "done":
        return f"  {d['rx']} {d['name']}: {d['status_ko'] or d['status']} {d['message']}"
    if kind == "auto_confirm":
        return f"  {d['rx']} {'허락함' if d['allowed'] else '하지 않음'}"
    if kind == "speed_start":
        return f"속도 개선 시작 ({'데이터 요금 망: 다운로드 없이' if d['metered'] else '다운로드 측정'}), 후보 {', '.join(d['candidates']) or '없음'}"
    if kind == "speed_measure":
        return (f"  측정 [{d['label']}] 다운로드 {d.get('down_mbps')}Mbps, 공유기 {(d.get('idle_gw') or {}).get('median_ms')}ms, "
                f"외부 {(d.get('idle_ext') or {}).get('median_ms')}ms, 다운로드 중 지연 +{d.get('bloat_ms')}ms")
    if kind == "speed_bottleneck":
        return "병목: " + ("; ".join(n["text"] for n in d["bottlenecks"]) or "뚜렷한 곳 없음") + f" (측정 흔들림 {d['noise_pct']}%)"
    if kind == "speed_plan":
        return f"시도 순서 ({'AI' if d['source'] == 'ai' else '규칙'}): {', '.join(d['order']) or '없음'} - {d['reason']}"
    if kind == "speed_try":
        return f"  시도 {d['rx']} {d['name']} ({d['why']})"
    if kind == "speed_result":
        return f"  → {({'kept': '남김', 'reverted': '되돌림'}).get(d['result'], d['result'])}: {d['message']}"
    if kind == "speed_skip":
        return f"속도 개선 건너뜀: {d['reason']}"
    return None


def main(argv=None) -> int:
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(prog="python -m modes")
    ap.add_argument("auto", choices=["A", "B", "a", "b"])
    ap.add_argument("--sim")
    ap.add_argument("--no-ai", action="store_true")
    ap.add_argument("--no-fix", action="store_true", help="시뮬레이션에서 어떤 처방도 효과가 없게")
    a = ap.parse_args(argv)
    from ai.netdoc import OllamaClient
    from server.orchestrator import Orchestrator
    orch = Orchestrator(Store(), llm=OllamaClient())
    if not a.no_ai:
        st = orch.ai_status()
        print(f"AI: {st['state']} {st['detail']}")
        if st["state"] in ("cold", "ready"):
            try:                       # Modelfile이 바뀌었으면 먼저 반영 (P25, '이미 시도한 처방' 규칙 등)
                print("AI 지시문 확인:", orch.llm.sync_model())
            except Exception as e:
                print("AI 지시문 갱신 실패 (이전 버전으로 진행):", e)
    backend = None
    if a.no_fix:
        if not a.sim:
            ap.error("--no-fix는 --sim과 같이 써야 합니다")
        from prescriptions.engine import SimBackend

        class NoFix(SimBackend):
            def call(self, rx, action, args, chosen_by):
                r = super().call(rx, action, args, chosen_by)
                self.fixed = False
                return r
        backend = NoFix(a.sim)
    job = orch.start_auto(a.auto.upper(), "sim" if a.sim else "live", a.sim, not a.no_ai, backend=backend)
    seq = 0
    while True:
        evs = job.since(seq)
        seq += len(evs)
        for e in evs:
            if e["type"] == "confirm_request":
                d = e["data"]
                ans = input(f"\n확인: {d['rx']} {d['name']} - {d['why']}\n하시겠어요? (y/N) ").strip().lower()
                job.answer(d["key"], ans in ("y", "yes", "ㅛ"))
                continue
            s = _line(e["type"], e["data"])
            if s:
                print(s, flush=True)
            if e["type"] == "failed":
                print("오류:", e["data"]["message"])
        if job.done and seq >= len(job.events):
            break
        time.sleep(0.2)
    rep = job.final or {}
    print("\n==== 결과 ====")
    if rep.get("repair"):
        r = rep["repair"]
        print(f"연결: {r['summary']}")
        for k in r["kept"]:
            print(f"  바꾼 것: {k['rx']} {k['name']}")
        for k in r["reverted"]:
            print(f"  효과 없어 되돌린 것: {k['rx']} {k['name']}")
    if rep.get("speed"):
        s = rep["speed"]
        print(f"속도: {s['summary']}  (데이터 {s.get('data_mb')}MB, {s['duration_sec']}초)")
        for n in s["bottlenecks"]:
            print(f"  - {n['text']}")
    d = netdoc_paths.DATA / "auto"
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"auto_{time.strftime('%Y%m%d_%H%M%S')}.json"
    p.write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"\n저장: {p}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
