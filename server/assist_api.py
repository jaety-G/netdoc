"""비서 API (/api/assist/...). 채팅 화면이 쓴다. 보안 규칙(127.0.0.1, X-NetDoc 헤더)은 server/main.py 미들웨어 그대로."""
from __future__ import annotations

import sys

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel


class ChatIn(BaseModel):
    text: str


class ConfirmIn(BaseModel):
    id: str
    yes: bool


class RoomIn(BaseModel):
    name: str


class PressIn(BaseModel):
    goal: str = "stable"


class TimetableIn(BaseModel):
    text: str | None = None
    entries: list[dict] | None = None


class SimIn(BaseModel):
    here: str | None = None
    move: bool = False              # here를 적용할지 (None = 학교 밖)
    app: str | None = None
    on: bool | None = None
    download: float | None = None
    degrade: str | None = None      # 공유기 주소
    loss: float | None = None       # None이면 원래대로
    speed: float | None = None      # 시뮬레이션 시계 배속


def make_router(get_assistant) -> APIRouter:
    r = APIRouter(prefix="/api/assist")

    def A():
        a = get_assistant()
        if a is None:
            raise HTTPException(503, "비서를 아직 준비하지 못했어요")
        return a

    @r.get("/status")
    def status():
        a = A()
        return a.status() | {"tasks": a.runner.views()[:8], "rooms": a.rooms()}

    @r.get("/messages")
    def messages(after: int = 0):
        return {"messages": A().messages(after)}

    @r.post("/chat")
    def chat(body: ChatIn):
        if not body.text.strip():
            raise HTTPException(400, "할 말을 적어 주세요")
        return {"messages": A().chat(body.text)}

    @r.post("/confirm")
    def confirm(body: ConfirmIn):
        res = A().confirm(body.id, body.yes)
        if not res.get("ok"):
            raise HTTPException(404, "이미 처리했거나 없는 확인이에요")
        return res

    @r.get("/rooms")
    def rooms():
        return {"rooms": A().rooms()}

    @r.post("/rooms")
    def add_room(body: RoomIn):
        try:
            return A().add_room(body.name)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @r.patch("/rooms/{room_id}")
    def rename_room(room_id: int, body: RoomIn):
        try:
            return A().db.rename_room(room_id, body.name)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @r.delete("/rooms/{room_id}")
    def delete_room(room_id: int):
        if not A().db.delete_room(room_id):
            raise HTTPException(404, "없는 강의실")
        return {"ok": True}

    @r.post("/rooms/{room_id}/connect")
    def press(room_id: int, body: PressIn):
        if body.goal not in ("stable", "fast", "low_latency"):
            raise HTTPException(400, "기준은 stable / fast / low_latency")
        try:
            return A().press_room(room_id, body.goal)
        except KeyError:
            raise HTTPException(404, "없는 강의실")

    @r.get("/rooms/{room_id}/aps")
    def aps(room_id: int, goal: str = "stable"):
        return A().ranking(room_id, goal)

    @r.get("/tasks")
    def tasks():
        return {"tasks": A().runner.views()}

    @r.post("/tasks/{task_id}/cancel")
    def cancel(task_id: str):
        if not A().runner.cancel(task_id):
            raise HTTPException(404, "진행 중인 작업이 아니에요")
        return {"ok": True}

    @r.get("/timetable")
    def get_tt():
        return {"entries": A().db.timetable()}

    @r.post("/timetable")
    def post_tt(body: TimetableIn):
        a = A()
        if body.entries is not None:
            a.save_timetable(body.entries)
            return {"entries": a.db.timetable()}
        if not (body.text or "").strip():
            raise HTTPException(400, "시간표를 붙여 넣어 주세요")
        return a.read_timetable(body.text)

    @r.get("/notices")
    def notices():
        a = A()
        out, a.notices[:] = list(a.notices), []
        return {"notices": out}

    @r.post("/sim")
    def sim(body: SimIn):
        a = A()
        net = a.net
        if not getattr(net, "sim", False):
            raise HTTPException(400, "시뮬레이션에서만 됩니다")
        if body.move:
            net.move(body.here)
        if body.app and body.on is not None:
            net.set_app(body.app, body.on)
        if body.download is not None:
            net.set_download(body.download)
        if body.degrade:
            net.degrade(body.degrade.lower(), body.loss)
        if body.speed and hasattr(a.clock, "speed") and hasattr(a.clock, "_t0"):
            a.clock.speed = max(1.0, min(120.0, body.speed))
        return net.state()

    @r.post("/tick")
    def tick():
        A().tick()
        return {"ok": True}

    return r


def make_assistant(store, llm, orch, *, background: bool):
    """서버가 쓸 비서. Windows가 아니면 시뮬레이션 캠퍼스 (30배 빠른 시계)"""
    from assist.clock import RealClock, SimClock
    from assist.net import LiveNet, SimNet
    from assist.service import Assistant
    live = sys.platform == "win32"
    clock = RealClock() if live else SimClock(30)
    net = LiveNet() if live else SimNet(clock)

    def repair() -> str:
        try:
            job = orch.start_auto("A", "live" if live else "sim", None if live else "F06", True)
            return f"고장 고치기를 시작했어요 (작업 {job.id}). '고치기' 화면에서 진행을 볼 수 있어요"
        except Exception as e:
            return f"고장 고치기를 시작하지 못했어요: {e}"

    def speedup() -> str:
        try:
            job = orch.start_auto("B", "live" if live else "sim", None if live else "F10", True)
            return f"속도 개선을 시작했어요 (작업 {job.id}). '고치기' 화면에서 진행을 볼 수 있어요"
        except Exception as e:
            return f"속도 개선을 시작하지 못했어요: {e}"

    return Assistant(store, llm, net=net, clock=clock, hooks={"repair": repair, "speedup": speedup},
                     autostart=background)
