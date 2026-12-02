"""NetDoc.exe 진입점.

  NetDoc.exe                 서버를 켜고 브라우저로 화면을 연다
  NetDoc.exe --sim           가상 캠퍼스로 켠다 (PC 와이파이를 건드리지 않음, 8766번 포트, 기록은 netdoc_sim.db)
  NetDoc.exe check [...]     명령줄 검사 (python -m checks 와 같음)
  NetDoc.exe selftest        묶인 파일·저장 폴더·판정 코드를 점검
"""
from __future__ import annotations

import sys
import traceback


def _console_utf8() -> None:
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleTitleW("넷닥 NetDoc")
        except Exception:
            pass
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def selftest() -> int:
    import netdoc_paths as P
    from checks.diagnose import rule_diagnosis
    from checks.runner import run_all
    from checks.simulate import SCENARIOS
    from server.main import VERSION

    problems: list[str] = []

    def check(label: str, ok: bool, detail: str = "") -> None:
        print(f"  {'통과' if ok else '실패'}  {label}{f'  ({detail})' if detail else ''}")
        if not ok:
            problems.append(label)

    print(f"넷닥 {VERSION} 자체 점검 ({'exe' if P.FROZEN else '개발 폴더'})")
    print(f"  자원: {P.RES}")
    print(f"  기록: {P.DATA}")
    from gateway.readonly import CATALOG
    from gateway.write import WRITE_CATALOG
    for spec in CATALOG.values():
        if getattr(spec, "kind", "") == "ps" and not spec.write:
            check(f"검사 스크립트 {spec.script}", (P.PS_DIR / spec.script).is_file())
    rx_dir = P.RES / "prescriptions" / "ps"
    for script in sorted({spec.script for spec in WRITE_CATALOG.values()} | {"_common.ps1"}):
        check(f"처방 스크립트 {script}", (rx_dir / script).is_file())
    if sys.platform == "win32":
        # 처방 스크립트가 실제로 도는지: P02의 백업 단계는 아무것도 바꾸지 않고 결과 한 줄만 낸다 (_common.ps1 포함 확인)
        try:
            from gateway import Gateway
            r = Gateway().run("rx_P02", requester="selftest", approved=True, Action="backup")
            check("처방 스크립트 실행 (P02 백업 단계)", bool(r.data and r.data.get("ok")), (r.stderr or "")[:200])
        except Exception as e:
            check("처방 스크립트 실행 (P02 백업 단계)", False, f"{type(e).__name__}: {e}")
    for name in ("index.html", "app.js", "style.css", "chat.js", "chat.css", "theme-dusk.css", "theme-ribbon.css",
                 "fonts/plex-sans-kr-400.woff2"):
        check(f"화면 {name}", (P.WEB_DIR / name).is_file())
    check("AI 출력 형식 schema.json", (P.AI_DIR / "schema.json").is_file())

    try:
        P.RUNS_DIR.mkdir(parents=True, exist_ok=True)
        probe = P.RUNS_DIR / ".selftest"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        check("기록 폴더 쓰기", True, str(P.RUNS_DIR))
    except OSError as e:
        check("기록 폴더 쓰기", False, str(e))

    try:
        from storage import Store
        s = Store(":memory:")
        s.close()
        check("SQLite 기록 저장소", True)
    except Exception as e:
        check("SQLite 기록 저장소", False, str(e))

    bad = []
    for sid, (_, _, exp) in SCENARIOS.items():
        d = rule_diagnosis(run_all(sim=sid, save=False).findings)
        if d["root_cause_check"] != exp["root"] or d["prescriptions"] != exp["rx"]:
            bad.append(sid)
    check(f"규칙 진단 시뮬레이션 {len(SCENARIOS) - len(bad)}/{len(SCENARIOS)}", not bad, ", ".join(bad))

    from prescriptions.engine import SimBackend, execute
    bad_rx = []
    for sid, rx in (("F01", ["P02", "P01"]), ("F05", ["P07"]), ("F07", ["P10", "P09"])):
        run = run_all(sim=sid, save=False)
        d = rule_diagnosis(run.findings)
        out = execute(rx, run_id=f"selftest_{sid}", findings=run.findings, final=d | {"rule": d},
                      backend=SimBackend(sid, delay=0), emit=lambda k, v: None)
        if not out["compare"]["resolved"]:
            bad_rx.append(sid)
    check("처방 엔진 시뮬레이션 3/3" if not bad_rx else "처방 엔진 시뮬레이션", not bad_rx, ", ".join(bad_rx))

    try:
        import uvicorn
        assert callable(uvicorn.run)
        from server.main import create_app
        from storage import Store
        create_app(store=Store(":memory:"), warmup=False)
        check("서버 구성", True)
    except Exception as e:
        check("서버 구성", False, f"{type(e).__name__}: {e}")

    from ai.netdoc import OllamaClient
    a = OllamaClient().available()
    if not a["running"]:
        print("  안내  Ollama가 꺼져 있음: 넷닥은 규칙 판정만으로 동작합니다")
    elif not a["model"]:
        print(f"  안내  {a['error']}")
    else:
        print("  통과  Ollama netdoc 모델")

    print("\n점검 결과:", "모두 통과" if not problems else f"실패 {len(problems)}개 - {', '.join(problems)}")
    return 1 if problems else 0


def main(argv=None) -> int:
    argv = [x for x in (sys.argv[1:] if argv is None else argv) if x != "--no-pause"]
    _console_utf8()
    if argv and argv[0] in ("check", "checks"):
        from checks.__main__ import main as checks_main
        return checks_main(argv[1:])
    if argv and argv[0] == "selftest":
        return selftest()
    if "--sim" in argv:     # 가상 캠퍼스: netdoc_paths를 처음 불러오기 전에 정해야 함
        import os
        os.environ["NETDOC_SIM"] = "1"
        argv = [x for x in argv if x != "--sim"]
        if "--port" not in argv:    # 실제 넷닥(8765)과 같이 켜도 섞이지 않게
            argv += ["--port", "8766"]
    from server.__main__ import main as server_main
    return server_main(argv)


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    try:
        code = main()
    except KeyboardInterrupt:
        code = 0
    except Exception:
        traceback.print_exc()
        code = 1
    if code and getattr(sys, "frozen", False) and "--no-pause" not in sys.argv:
        try:
            input("\n오류가 있습니다. Enter를 누르면 창이 닫힙니다.")
        except Exception:
            pass
    sys.exit(code)
