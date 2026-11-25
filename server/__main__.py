"""python -m server (또는 NetDoc.exe)  →  http://127.0.0.1:8765 를 열고 브라우저를 띄운다."""
from __future__ import annotations

import argparse
import json
import socket
import sys
import threading
import urllib.request
import webbrowser

import netdoc_paths

from .main import HOST, PORT, VERSION, create_app


def already_running(port: int) -> bool:
    """이미 켜진 넷닥이 있으면 새로 띄우지 않고 그 화면을 연다 (exe를 두 번 눌렀을 때)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{HOST}:{port}/api/status", timeout=1.5) as r:
            return "version" in json.loads(r.read().decode("utf-8"))
    except Exception:
        return False


def port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((HOST, port))
            return True
        except OSError:
            return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="NetDoc", description="넷닥 서버 (127.0.0.1 전용)")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않음")
    ap.add_argument("--no-warmup", action="store_true", help="시작할 때 AI 모델 예열 안 함")
    ap.add_argument("--no-pause", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    url = f"http://{HOST}:{a.port}/"

    if already_running(a.port):
        print(f"넷닥이 이미 실행 중입니다: {url}")
        if not a.no_browser:
            webbrowser.open(url)
        return 0
    if not port_free(a.port):
        print(f"{a.port}번 포트를 다른 프로그램이 쓰고 있습니다. 다른 번호로 실행하세요: NetDoc --port 8766")
        return 1

    app = create_app(port=a.port, warmup=not a.no_warmup)
    print(f"넷닥 {VERSION}" + ("  [가상 캠퍼스: 이 PC 와이파이를 건드리지 않음]" if netdoc_paths.SIM else ""), flush=True)
    print(f"  화면:  {url}")
    print(f"  기록:  {netdoc_paths.DATA}")
    print("  이 창을 닫거나 Ctrl+C를 누르면 넷닥이 꺼집니다.", flush=True)
    if not a.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    import uvicorn
    uvicorn.run(app, host=HOST, port=a.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
