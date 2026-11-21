"""넷닥 서버 (FastAPI). 127.0.0.1에서만 열린다.

보안
- 주소는 127.0.0.1 고정 (같은 와이파이의 다른 사람이 접속 불가)
- Host 헤더가 127.0.0.1/localhost가 아니면 거부 (DNS 리바인딩 차단)
- POST는 X-NetDoc 헤더가 있어야 받음 + Origin이 다르면 거부 (다른 웹사이트가 몰래 진단·처방을 요청하지 못하게)
"""
from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import netdoc_paths
from ai.netdoc import OllamaClient
from checks.simulate import SCENARIOS
from prescriptions.catalog import CATALOG
from storage import Store

from .orchestrator import Busy, Orchestrator

HOST = "127.0.0.1"
PORT = 8765
WEB = netdoc_paths.WEB_DIR
VERSION = "0.9.0"   # 버전 기록은 README의 "버전 기록" (0.기능.수정, 대회 제출판이 1.0.0)


class ApplyIn(BaseModel):
    rx: list[str]


class AutoIn(BaseModel):
    auto: str = "A"             # A 연결 복구, B 속도 개선, auto 한 줄 증상으로 AI가 고름, D 더 좋은 공유기로 (실험)
    mode: str = "live"          # live / sim
    sim: str | None = None
    use_llm: bool = True
    symptom: str = ""           # auto: '유튜브만 안 열려요' 같은 한 줄 증상


class AiSettingsIn(BaseModel):
    gemini_key: str | None = None   # 빈 문자열이면 키 지우기
    gemini_model: str | None = None
    external: bool | None = None


class CampusIn(BaseModel):
    kind: str = "recommend"         # record 여기 기록 / recommend 잘 터지는 곳 찾기
    place: str = ""
    mode: str = "live"
    sim: str | None = None
    use_llm: bool = True


class AnswerIn(BaseModel):
    key: str
    yes: bool


class DiagnoseIn(BaseModel):
    mode: str = "live"          # live / sim
    sim: str | None = None
    use_llm: bool = True


def create_app(*, store: Store | None = None, llm: OllamaClient | None = None, runs_dir=None,
               port: int = PORT, warmup: bool = True, assistant=None) -> FastAPI:
    """warmup=False(테스트): AI 예열도, 비서의 배경 작업(수업 전 묻기·고정 지키기)도 띄우지 않음"""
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
            if request.headers.get("x-netdoc") != "1":
                return JSONResponse({"detail": "넷닥 화면에서 온 요청이 아닙니다"}, status_code=403)
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        return resp

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html")

    @app.post("/api/campus")
    def campus_start(body: CampusIn):
        if body.mode == "live" and sys.platform != "win32":
            raise HTTPException(400, "실제 기록은 Windows에서만 됩니다. 개발 도구에서 시뮬레이션을 고르세요")
        try:
            job = orch.start_campus(body.kind, body.place, body.mode, body.sim, body.use_llm)
        except Busy as e:
            raise HTTPException(409, {"message": "이미 진행 중입니다", "job_id": str(e)})
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"job_id": job.id}

    @app.get("/api/campus/places")
    def campus_places():
        from modes.campus import place_stats
        from modes import apinfo
        recs = store.places()
        names = apinfo.labels(recs)
        rows = []
        for r in recs:
            ann = ((r.get("aps_info") or {}).get(r.get("bssid") or "") or {}).get("name")
            rows.append({k: v for k, v in r.items() if k not in ("fingerprint", "aps_info")}
                        | {"label": apinfo.name_of(r.get("bssid"), names, ann),
                           "nearby": len(r.get("aps_info") or {}) or r.get("aps")})
        from modes.campus import ap_groups
        return {"places": place_stats(recs), "records": rows, "groups": ap_groups(recs, names)}

    @app.delete("/api/campus/records/{rec_id}")
    def campus_delete(rec_id: int):
        if not store.delete_place_record(rec_id):
            raise HTTPException(404, "기록이 없어요")
        return {"ok": True}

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
            "live_supported": sys.platform == "win32",
            "ai": orch.ai_status(),
            "busy": cur.id if cur and not cur.done else None,
            "scenarios": [{"id": k, "desc": v[0]} for k, v in SCENARIOS.items()],
            "llm_estimate_sec": orch.llm_estimate_sec(),
        }

    @app.get("/api/catalog")
    def catalog():
        return {k: v.to_dict() for k, v in CATALOG.items()}

    @app.post("/api/diagnose")
    def start(body: DiagnoseIn):
        if body.mode == "live" and sys.platform != "win32":
            raise HTTPException(400, "실제 검사는 Windows에서만 됩니다. 개발 도구에서 시뮬레이션을 고르세요")
        try:
            job = orch.start(body.mode, body.sim, body.use_llm)
        except Busy as e:
            raise HTTPException(409, {"message": "이미 진단 중입니다", "job_id": str(e)})
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"job_id": job.id}

    @app.post("/api/auto")
    def auto(body: AutoIn):
        """버튼 하나: 검사 → 처방 자동 적용 → 실패 시 AI 재추론. 버튼을 누른 것이 승인 (P22·P23만 따로 확인)."""
        if body.mode == "live" and sys.platform != "win32":
            raise HTTPException(400, "실제 검사는 Windows에서만 됩니다. 개발 도구에서 시뮬레이션을 고르세요")
        try:
            job = orch.start_auto(body.auto, body.mode, body.sim, body.use_llm, symptom=body.symptom)
        except Busy as e:
            raise HTTPException(409, {"message": "이미 진행 중입니다", "job_id": str(e)})
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"job_id": job.id}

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

    @app.post("/api/runs/{run_id}/apply")
    def apply(run_id: str, body: ApplyIn):
        """사용자가 고른 처방만 적용 (이것이 승인). 진단이 제안한 처방 밖은 거부."""
        try:
            job = orch.start_apply(run_id, body.rx)
        except Busy as e:
            raise HTTPException(409, {"message": "다른 작업이 진행 중입니다", "job_id": str(e)})
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"job_id": job.id}

    @app.get("/api/runs/{run_id}/audit")
    def audit(run_id: str):
        return store.audit_for(run_id)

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

    @app.get("/api/runs")
    def runs(limit: int = 20):
        return store.list_runs(min(max(limit, 1), 100))

    @app.get("/api/runs/{run_id}")
    def run_detail(run_id: str):
        r = store.get_run(run_id)
        if not r:
            raise HTTPException(404, "없는 기록")
        return r

    app.mount("/static", StaticFiles(directory=WEB), name="static")
    return app
