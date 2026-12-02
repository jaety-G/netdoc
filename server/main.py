"""넷닥 서버 (FastAPI). 127.0.0.1에서만 열린다.

보안
- 주소는 127.0.0.1 고정 (같은 와이파이의 다른 사람이 접속 불가)
- Host 헤더가 127.0.0.1/localhost가 아니면 거부 (DNS 리바인딩 차단)
- POST는 X-NetDoc 헤더가 있어야 받음 + Origin이 다르면 거부 (다른 웹사이트가 몰래 진단·처방을 요청하지 못하게)
"""
from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import netdoc_paths
from ai.netdoc import OllamaClient
from prescriptions.catalog import CATALOG
from storage import Store

from .orchestrator import Orchestrator

HOST = "127.0.0.1"
PORT = 8765
WEB = netdoc_paths.WEB_DIR
VERSION = "1.0.0"   # 버전 기록은 README의 "버전 기록". exe 파일 정보(assets/version_info.txt)도 같이 바꿈


class AiSettingsIn(BaseModel):
    gemini_key: str | None = None   # 빈 문자열이면 키 지우기
    gemini_model: str | None = None
    external: bool | None = None


class AnswerIn(BaseModel):
    key: str
    yes: bool


_EXIT_HANDLERS: list = []


def _on_exit(fn) -> None:
    """넷닥이 꺼질 때 fn을 부름: 보통 종료(atexit)와 Windows 콘솔 창 닫기·로그오프·종료. 창 닫기는 몇 초 안에 끝내야 함"""
    import atexit
    atexit.register(fn)
    if sys.platform != "win32":
        return
    import ctypes
    handler_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)

    def handler(event: int) -> bool:
        if event in (0, 1, 2, 5, 6):       # Ctrl+C, Ctrl+Break, 창 닫기, 로그오프, Windows 종료
            try:
                fn()
            except Exception:
                pass
        return False                        # 종료는 원래대로 진행

    cb = handler_type(handler)
    _EXIT_HANDLERS.append(cb)               # 가비지 수집되지 않게 붙잡아 둠
    ctypes.windll.kernel32.SetConsoleCtrlHandler(cb, True)


def create_app(*, store: Store | None = None, llm: OllamaClient | None = None, runs_dir=None,
               port: int = PORT, warmup: bool = True, assistant=None, auth_token: str | None = None) -> FastAPI:
    """warmup=False(테스트): AI 예열도, 비서의 배경 작업(위치 묻기·고정 풀기)도 띄우지 않음.
    실제 실행(warmup=True)에서는 실행마다 난수 토큰을 발급해 화면(index.html)에만 심고 X-NetDoc 헤더로 검사한다."""
    token = auth_token if auth_token is not None else (secrets.token_urlsafe(24) if warmup else "1")
    store = store or Store()
    if llm is None:
        # 외부 AI(Gemini) 먼저, 인터넷이 안 되거나 실패하면 로컬 AI(Ollama netdoc)
        from ai.gemini import HybridClient
        llm = HybridClient(OllamaClient())
    if hasattr(llm, "on_call"):        # 모든 AI 호출을 기록 (모델, 걸린 시간, 성공 여부)
        llm.on_call = store.save_ai_call
    orch = Orchestrator(store, llm=llm, runs_dir=runs_dir)
    orch.version = VERSION
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    from .assist_api import make_assistant, make_router
    asst = assistant or make_assistant(store, llm, orch, background=warmup)
    if warmup:
        _on_exit(asst.stop)     # 창 닫기(X)로 꺼도 작업 취소·고정 풀기 (11/30, lifespan은 Ctrl+C로 끌 때만 불림)

    @asynccontextmanager
    async def lifespan(_app):
        if warmup:
            orch.warmup_async()
        yield
        asst.stop()             # 넷닥을 끄면 고정한 공유기를 풀어 둠

    app = FastAPI(title="NetDoc", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.orch = orch
    app.state.store = store
    app.state.assistant = asst
    app.state.auth_token = token
    app.include_router(make_router(lambda: asst))

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "")
        if host not in allowed_hosts:
            return JSONResponse({"detail": "127.0.0.1 주소로만 접속할 수 있습니다"}, status_code=403)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if origin and origin not in allowed_origins:
                return JSONResponse({"detail": "다른 사이트에서 온 요청은 받지 않습니다"}, status_code=403)
            if not hmac.compare_digest(request.headers.get("x-netdoc", ""), token):
                return JSONResponse({"detail": "넷닥 화면에서 온 요청이 아닙니다"}, status_code=403)
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.get("/")
    def index():
        html = (WEB / "index.html").read_text(encoding="utf-8")
        meta = f'<meta name="netdoc-token" content="{token}">'
        html = html.replace("</head>", f"  {meta}\n</head>", 1) if "</head>" in html else meta + html
        return HTMLResponse(html)

    @app.get("/api/ai/usage")
    def ai_usage():
        """개발 도구: Gemini 몇 번, 로컬 몇 번, 평균 몇 초, 로컬로 넘긴 이유"""
        from ai.usage import PURPOSE_KO
        return store.ai_usage() | {"purpose_ko": PURPOSE_KO}

    @app.get("/api/ai/settings")
    def ai_settings():
        st = getattr(orch.llm, "status", None)
        return st() if st else {"external": False, "has_key": False, "unsupported": True}

    @app.post("/api/ai/settings")
    def set_ai_settings(body: AiSettingsIn):
        if not hasattr(orch.llm, "configure"):
            raise HTTPException(400, "이 실행에서는 외부 AI 설정을 바꿀 수 없어요")
        from ai.gemini import ExternalDown, GeminiClient, load_settings, save_settings
        key = body.gemini_key.strip() if body.gemini_key is not None else None
        test = None
        if key:
            try:   # 키가 맞는지 모델 목록으로 확인 (글을 보내지 않음)
                names = GeminiClient(key).models()
                test = {"ok": bool(names), "models": names[:5],
                        "message": "키 확인됨" if names else "키는 맞지만 쓸 수 있는 글 생성 모델이 없음"}
            except ExternalDown as e:
                test = {"ok": False, "message": str(e)[:200], "kind": e.kind}
                if e.kind == "auth":
                    raise HTTPException(400, "Gemini 키가 맞지 않아요")
        save_settings(gemini_key=key, gemini_model=body.gemini_model, external=body.external)
        orch.llm.configure(load_settings())
        orch.ai_status()
        return orch.llm.status() | {"test": test}

    @app.get("/api/status")
    def status():
        cur = orch.current
        return {
            "version": VERSION,
            "platform": sys.platform,
            "live_supported": netdoc_paths.LIVE,
            "ai": orch.ai_status(),
            "busy": cur.id if cur and not cur.done else None,
        }

    @app.get("/api/catalog")
    def catalog():
        return {k: v.to_dict() for k, v in CATALOG.items()}

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str):
        """취소 버튼: 설정을 바꾸기 전이면 바로, 바꾸는 중이면 지금 처방을 확인까지 마치고 멈춤"""
        r = orch.cancel(job_id)
        if r is None:
            raise HTTPException(404, "작업이 없습니다")
        return r

    @app.post("/api/jobs/{job_id}/answer")
    def answer(job_id: str, body: AnswerIn):
        if not orch.answer(job_id, body.key, body.yes):
            raise HTTPException(404, "기다리는 확인 요청이 없습니다")
        return {"ok": True}

    @app.get("/api/jobs/{job_id}/events")
    async def events(job_id: str, request: Request, since: int = 0):
        job = orch.jobs.get(job_id)
        if not job:
            raise HTTPException(404, "없는 진단")
        last = request.headers.get("last-event-id")
        seq = int(last) + 1 if last and last.isdigit() else since

        async def gen():
            nonlocal seq
            yield "retry: 1000\n\n"
            while True:
                for e in job.since(seq):
                    yield f"id: {e['seq']}\nevent: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
                    seq = e["seq"] + 1
                if job.done and seq >= len(job.events):
                    break
                if await request.is_disconnected():
                    break
                await asyncio.sleep(0.15)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"X-Accel-Buffering": "no"})

    app.mount("/static", StaticFiles(directory=WEB), name="static")
    return app
