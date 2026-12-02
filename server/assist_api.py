"""비서 API (/api/assist/...). 채팅 화면이 쓴다. 보안 규칙(127.0.0.1, X-NetDoc 헤더)은 server/main.py 미들웨어 그대로."""
from __future__ import annotations

import os
import threading
import time

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel


class ChatIn(BaseModel):
    text: str


class ConfirmIn(BaseModel):
    id: str
    yes: bool


class RoomIn(BaseModel):
    name: str


class HereIn(BaseModel):
    room_id: int | None = None


class PressIn(BaseModel):
    goal: str = "stable"


class SimIn(BaseModel):
    here: str | None = None
    move: bool = False              # here를 적용할지 (None = 학교 밖)
    app: str | None = None
    on: bool | None = None
    download: float | None = None
    degrade: str | None = None      # 공유기 주소
    loss: float | None = None       # None이면 원래대로
    speed: float | None = None      # 시뮬레이션 시계 배속
    radio: str | None = None        # 와이파이 켜짐 흉내: On / Off / Disabled (학교 가상 캠퍼스, 11/27)
    portal: bool | None = None      # 학교 와이파이 로그인 만료 흉내 (공유기는 되는데 인터넷만 안 됨)


class CollectIn(BaseModel):
    place: str
    fixed: bool = False             # False: 상위 5개 찾기, True: 상위 5개 쌓기
    cycles: int = 0                 # 돌릴 사이클 수 (0 = 멈출 때까지)


def make_router(get_assistant) -> APIRouter:
    from assist.collect import Collector
    r = APIRouter(prefix="/api/assist")
    col = Collector()

    def A():
        a = get_assistant()
        if a is None:
            raise HTTPException(503, "비서를 아직 준비하지 못했어요")
        return a

    # ---------------------------------------------------------------- 공유기 데이터 모으기 (assist/collect.py)
    @r.get("/collect")
    def collect_view(place: str = ""):
        return col.view(place.strip() or None)

    @r.post("/collect")
    def collect_start(body: CollectIn):
        a = A()
        place = body.place.strip()
        if not place or len(place) > 30:
            raise HTTPException(400, "장소 이름을 30자 안으로 적어 주세요")
        if getattr(a.net, "sim", False):
            raise HTTPException(400, "실제 PC에서만 모을 수 있어요 (가상 캠퍼스에서는 안 됨)")
        if a.runner.active():       # 지키기 작업과 수집이 서로 공유기를 바꾸지 않게
            raise HTTPException(409, "진행 중인 작업이 있어요. 끝나거나 취소한 뒤 모아 주세요")
        try:
            col.start(a.net, place, body.fixed, body.cycles)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except RuntimeError as e:
            raise HTTPException(409, str(e))
        return col.view()

    @r.post("/collect/stop")
    def collect_stop():
        col.stop()
        return col.view()

    @r.get("/status")
    def status():
        a = A()
        return a.status() | {"tasks": a.runner.views()[:8], "rooms": a.rooms()}

    @r.get("/live")
    def live():
        return A().live()

    @r.get("/messages")
    def messages(after: int = 0):
        return {"messages": A().messages(after)}

    @r.post("/chat")
    def chat(body: ChatIn):
        if not body.text.strip():
            raise HTTPException(400, "할 말을 적어 주세요")
        return {"messages": A().chat(body.text)}

    @r.post("/chat/stop")
    def chat_stop():
        return {"ok": A().stop_chat()}

    @r.post("/confirm")
    def confirm(body: ConfirmIn):
        a = A()
        if body.id in a.confirms:      # 버튼으로 고른 것도 대화 기록에 (11/27 시험: 화면에 '보내는 중'으로 남고 다음 말 자리가 밀림)
            a.db.add_chat("user", "네, 해 주세요" if body.yes else "아니요", a.clock.now())
        res = a.confirm(body.id, body.yes)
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
        a = A()
        if not a.db.delete_room(room_id):
            raise HTTPException(404, "없는 강의실")
        if a.brain.room_id == room_id:          # 지금 장소를 지웠으면 장소 모름으로 (11/30)
            a.brain.set_room(None)
        return {"ok": True}

    @r.post("/here")
    def set_here(body: HereIn):
        try:
            return A().set_here(body.room_id)
        except KeyError:
            raise HTTPException(404, "없는 강의실")

    @r.post("/rooms/{room_id}/connect")
    def press(room_id: int, body: PressIn):
        if body.goal not in ("stable", "fast", "low_latency"):
            raise HTTPException(400, "기준은 stable / fast / low_latency")
        try:
            return A().press_room(room_id, body.goal)
        except KeyError:
            raise HTTPException(404, "없는 강의실")

    @r.post("/tasks/{task_id}/cancel")
    def cancel(task_id: str):
        if not A().runner.cancel(task_id):
            raise HTTPException(404, "진행 중인 작업이 아니에요")
        return {"ok": True}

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
        if body.radio in ("On", "Off", "Disabled") and hasattr(net, "set_radio"):
            net.set_radio(body.radio)
        if body.portal is not None and hasattr(net, "set_portal"):
            net.set_portal(body.portal)
        if body.speed and hasattr(a.clock, "speed") and hasattr(a.clock, "_t0"):
            a.clock.speed = max(1.0, min(120.0, body.speed))
        return net.state()

    @r.post("/history/clear")
    def clear_history():
        return A().clear_history()

    @r.post("/sim/reset")
    def sim_reset():
        try:
            return A().reset_demo()
        except RuntimeError as e:
            raise HTTPException(400, str(e))

    return r


def fix_summary(rep: dict | None) -> str:
    """고장 고치기·속도 개선 결과 → 대화 한 줄 (화면 renderAuto의 제목과 같은 기준)"""
    if not rep:
        return "고장 고치기가 끝났어요. 결과는 오른쪽에 있어요."
    r, sp = rep.get("repair") or {}, rep.get("speed") or {}
    after = r.get("after") or {}
    head = {"resolved": "고쳤어요", "normal": "노트북 쪽 고장은 없었어요", "detour": "다른 공유기로 옮겨 다시 연결했어요",
            "reboot": "네트워크 설정을 초기화했어요. PC를 다시 시작하면 끝나요"}.get(r.get("outcome") or "normal",
                                                                         "직접 확인이 필요한 부분이 있어요")
    if r.get("outcome") == "resolved" and (r.get("before") or {}).get("title"):
        head += f" ({r['before']['title']})"
    elif r.get("outcome") not in (None, "normal", "resolved", "detour", "reboot") and after.get("title"):
        head += f": {after['title']}"
    if sp:
        b, a = (sp.get("before") or {}).get("down_mbps"), (sp.get("after") or {}).get("down_mbps")
        if sp.get("kept") and b and a and sp.get("faster", True):
            head += f". 속도 {b:.0f} → {a:.0f}Mbps"
        elif sp.get("kept") and b and a:      # 남긴 설정은 있지만 마지막 측정이 확실히 빠르지 않음 (12/2)
            head += f". 마지막 속도는 {b:.0f} → {a:.0f}Mbps로 빨라지지 않았어요"
        elif a:
            head += f". 지금 속도 {a:.0f}Mbps"
    return head + ". 자세한 결과는 오른쪽에 있어요."


def make_assistant(store, llm, orch, *, background: bool):
    """서버가 쓸 비서. Windows가 아니거나 --sim이면 학교 가상 캠퍼스 (30배 빠른 시계, 실제 기록으로 움직임 assist/campusnet.py)"""
    import netdoc_paths
    from assist.clock import RealClock, SimClock
    from assist.net import LiveNet, SimNet
    from assist.service import Assistant
    live = netdoc_paths.LIVE
    clock = RealClock() if live else SimClock(30)
    if live:
        net = LiveNet()
    elif os.environ.get("NETDOC_SIM_CAMPUS") == "old":     # 옛 가상 캠퍼스 (손으로 정한 공유기 6개)
        net = SimNet(clock)
    else:
        from assist.campusnet import CampusNet
        net = CampusNet(clock, faults=os.environ.get("NETDOC_SIM_FAULTS", "1") != "0")

    box = {}

    def start(mode: str, sim: str, what: str) -> str:
        try:
            job = orch.start_auto(mode, "live" if live else "sim", None if live else sim, True)
        except Exception as e:
            return f"{what} 시작하지 못했어요: {e}"
        box["a"].fix_job = {"id": job.id, "kind": mode}       # 화면이 오른쪽에 진행을 그린다
        threading.Thread(target=tell_when_done, args=(job,), daemon=True).start()
        return f"{what} 시작했어요. 오른쪽에서 진행을 볼 수 있어요"

    def tell_when_done(job) -> None:
        """끝나면 결과 한 줄을 대화에 남기고, 화면 새로고침 때 옛 결과 창이 다시 열리지 않게 fix_job을 비움"""
        for _ in range(1800):
            if getattr(job, "done", True):
                break
            time.sleep(1)
        evs = list(getattr(job, "events", []))
        fail_ev = next((e for e in reversed(evs) if e.get("type") == "failed"), None)
        cancel_ev = next((e for e in reversed(evs) if e.get("type") == "cancelled"), None)
        done_ev = next((e for e in reversed(evs) if e.get("type") == "done"), None)
        if fail_ev:
            err = (fail_ev.get("data") or {}).get("message") if isinstance(fail_ev.get("data"), dict) else ""
            msg = f"작업 중 오류가 났어요{f': {err}' if err else ''}. 자세한 내용은 오른쪽에 있어요."
            kind = "warn"
        elif cancel_ev or (done_ev and isinstance(done_ev.get("data"), dict) and done_ev["data"].get("cancelled")):
            msg = "작업을 취소했어요."
            kind = "warn"
        else:
            rep = done_ev["data"].get("report") if done_ev and isinstance(done_ev.get("data"), dict) else None
            msg = fix_summary(rep)
            kind = "done"
        box["a"].say(msg, {"kind": kind, "job": getattr(job, "id", None)})
        if hasattr(job, "done"):
            time.sleep(3)           # 빠른 시뮬레이션 작업도 열린 화면이 한 번 잡아 볼 시간을 줌
            if (box["a"].fix_job or {}).get("id") == getattr(job, "id", None):
                box["a"].fix_job = None

    def repair_sim() -> str:
        """가상 캠퍼스의 고장 고치기 장면: 학교 캠퍼스는 지금 상태대로 (와이파이 꺼짐 = F11, 아니면 정상 F10), 옛 캠퍼스는 방화벽 차단 F06"""
        if getattr(net, "radio", None) and net.radio() == "Off":
            return "F11"
        return "F10" if getattr(net, "state", lambda: {})().get("campus") else "F06"

    asst = Assistant(store, llm, net=net, clock=clock, autostart=background, wait_place=background,
                     hooks={"repair": lambda: start("A", repair_sim(), "고장 고치기를"),
                            "speedup": lambda: start("B", "F10", "속도 개선을")})
    box["a"] = asst
    return asst
