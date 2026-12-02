"""다른 공유기(BSSID)로 옮기기에 쓰는 공용 부분: 후보 고르기, 측정 비교, 고정 풀기, 고장 고치기(A)의 '다른 공유기로 우회'.

  - candidates: 새로 스캔해서 후보를 고름 (같은 이름(SSID)의 다른 공유기 + 같은 공유기의 5GHz 와이파이)
  - release: 끝나면 고정을 풀어 Windows에 맡기고, 더 나쁜 곳을 고르면 다시 고정 (속도 개선 B도 씀)
  - run_roam: 후보에 실제로 붙어 재 보고 더 나은 곳에 남김 (detour가 씀)
  - detour: PC 밖 문제라 못 고쳤을 때 인터넷이 되는 공유기로 우회 (A)
예전에 화면 버튼으로 따로 있던 'D 모드(공유기 옮기기 실험)' 입구는 12/2에 뺐다. 채팅의 연결·연결 유지는 assist/brain.py가 맡는다.
"""
from __future__ import annotations

import time
from typing import Callable

from checks.c02_wifi import band_of, band_peer, bss_score, channel_of
from prescriptions import engine
from . import speed as speed_mode
import netdoc_cancel

MAX_TRIES = 3
MIN_QUALITY = 30          # 이보다 약한 공유기는 붙어 보지도 않음
MEASURE_MB = 10           # 후보마다 재므로 B모드(25~60MB)보다 적게
SETTLE_SEC = 3            # 옮긴 뒤 주소를 다시 받는 시간


def candidates(bss_raw: dict, max_tries: int = MAX_TRIES) -> list[dict]:
    """같은 SSID의 다른 공유기(점수 순) + 같은 공유기의 5GHz 와이파이(저장된 것)"""
    cur = (bss_raw or {}).get("current") or {}
    ssid, cur_bssid = cur.get("ssid"), str(cur.get("bssid") or "").lower()
    if not ssid:
        return []
    seen: dict[str, dict] = {}
    for b in bss_raw.get("bss") or []:
        k = str(b.get("bssid") or "").lower()
        q = int(b.get("quality") or 0)
        if b.get("ssid") != ssid or k == cur_bssid or b.get("type", 1) != 1 or q < MIN_QUALITY:
            continue
        band = band_of(b.get("freq_khz"))
        c = {"bssid": k, "ssid": ssid, "profile": cur.get("profile") or ssid, "quality": q, "band": band,
             "channel": channel_of(b.get("freq_khz")), "kind": "같은 이름의 다른 공유기", "score": bss_score(q, band)}
        if k not in seen or q > seen[k]["quality"]:
            seen[k] = c
    out = sorted(seen.values(), key=lambda c: -c["score"])
    cur_band = band_of(next((b.get("freq_khz") for b in bss_raw.get("bss") or []
                             if str(b.get("bssid") or "").lower() == cur_bssid), None))
    peer = band_peer(bss_raw, ssid, cur_bssid, cur.get("quality"), cur_band)
    if peer and peer["bssid"] not in seen:
        out.insert(0, peer | {"kind": "같은 공유기의 5GHz 와이파이", "score": bss_score(peer["quality"], peer["band"])})
    return out[:max_tries]


def works(m: dict, metered: bool) -> bool:
    """측정이 인터넷이 된다고 말하는가"""
    if not m.get("ok"):
        return False
    if metered:
        return (m.get("idle_ext") or {}).get("median_ms") is not None
    return m.get("down_mbps") is not None


def better(new: dict, best: dict, metered: bool) -> tuple[bool, str]:
    if works(new, metered) and not works(best, metered):
        return True, "지금까지의 공유기는 인터넷이 안 됐는데 여기는 됨"
    if not works(new, metered):
        return False, "이 공유기에서는 인터넷이 안 됨"
    return speed_mode.better(new, best, 0.1, metered)   # 한 번씩만 재므로 흔들림 10%로 보고 조심스럽게


def ap_text(ap: dict) -> str:
    return f"{ap.get('ssid')} {ap.get('bssid')} ({ap.get('band') or '?'} 채널 {ap.get('channel') or '?'}, 신호 {ap.get('quality')}%)"


class LiveRoamBackend(speed_mode.LiveSpeedBackend):
    size_mb = MEASURE_MB
    max_size_mb = MEASURE_MB


class SimRoamBackend(speed_mode.SimSpeedBackend):
    """시뮬레이션: 공유기마다 정해 둔 다운로드 속도 (None = 그 공유기는 인터넷이 안 됨)"""

    def __init__(self, sim: str, speeds: dict[str, float | None] | None = None, delay: float = 0.0):
        super().__init__(sim, delay=delay)
        from checks.simulate import scenario
        _, raws = scenario(sim)
        self.bss = raws["C02"]["bss"]
        self.cur = (self.bss.get("current") or {}).get("bssid")
        self.speeds = speeds or {}

    def scan(self, ies: bool = False) -> dict:
        return dict(self.bss, current=dict(self.bss.get("current") or {}, bssid=self.cur))

    def call(self, rx, action, args, chosen_by):
        r = super().call(rx, action, args, chosen_by)
        if action == "backup":
            return {"ok": True, "data": {"bssid": self.cur, "profile": args.get("WifiProfile")}}
        if action == "release":
            self.released = True
            pick = getattr(self, "windows_picks", None)        # 시험: Windows가 다른 공유기를 고르는 경우
            if pick:
                self.cur = pick
            return {"ok": True, "data": {"bssid": self.cur}}
        if action in ("apply", "restore"):
            self.cur = args.get("Bssid")
        return r

    def measure(self, metered: bool) -> dict:
        down = self.speeds.get(self.cur, 50.0)
        if down is None:
            return {"ok": True, "down_mbps": None, "idle_gw": {"median_ms": 3}, "idle_ext": {"median_ms": None},
                    "load_ext": {}, "errors": ["stream 0: timeout"], "metered": False}
        return {"ok": True, "down_mbps": down, "idle_gw": {"median_ms": 3}, "idle_ext": {"median_ms": 20},
                "load_ext": {"median_ms": 30}, "bloat_ms": 10, "errors": [], "metered": False}


def run_roam(findings: list, *, backend, emit: Callable[[str, dict], None], max_tries: int = MAX_TRIES,
             store=None) -> dict:
    t0 = time.monotonic()
    fs = {f.id: f for f in findings}
    if not (fs.get("C02") and fs["C02"].metrics.get("connected")):
        rep = {"mode": "D", "moved": False, "summary": "와이파이에 연결돼 있지 않아 공유기를 옮길 수 없어요. '인터넷이 안 돼요'를 먼저 눌러 주세요.",
               "trials": [], "candidates": []}
        emit("roam_done", rep)
        return rep
    emit("roam_scan", {})
    raw = backend.scan()
    cur = dict(raw.get("current") or {})
    cur |= {"band": band_of(next((b.get("freq_khz") for b in raw.get("bss") or []
                                  if str(b.get("bssid") or "").lower() == str(cur.get("bssid") or "").lower()), None))}
    cands = candidates(raw, max_tries)
    probe = backend.measure(True)
    metered = bool(probe.get("metered"))
    emit("roam_start", {"current": cur, "candidates": cands, "metered": metered})
    if not cands:
        rep = {"mode": "D", "moved": False, "before": {"ap": cur}, "after": {"ap": cur}, "trials": [], "candidates": [],
               "summary": "옮겨 갈 공유기가 없어요. 같은 이름의 다른 공유기가 근처에 없거나 신호가 너무 약해요."}
        emit("roam_done", rep)
        return rep
    base = backend.measure(metered)
    emit("roam_measure", {"label": "지금 공유기", "ap": cur, **_m(base)})
    best, best_ap = base, cur
    trials = []
    rel = None
    attempted = False

    def _safe_restore(back_args: dict | None) -> str:
        if back_args is None:
            return " (복원할 백업값 없음)"
        try:
            rr = backend.call("P24", "restore", back_args, "rule")
        except Exception as e:
            return f" (되돌리기 실패: {type(e).__name__}: {e})"
        return "" if rr.get("ok") else f" (되돌리기 실패: {rr.get('error')})"

    try:
        for c in cands:
            if netdoc_cancel.requested():      # 취소: 남은 공유기는 시도하지 않고, 아래 묶음 풀기는 그대로 함
                break
            args = {"Bssid": c["bssid"], "WifiProfile": c["profile"]}
            guid = (getattr(backend, "ctx", {}).get("adapter") or {}).get("guid")
            if guid:
                args["Guid"] = guid
            emit("roam_try", {"ap": c})
            b = backend.call("P24", "backup", args, "rule")
            if not b.get("ok"):
                trials.append({"ap": c, "result": "failed", "message": f"지금 공유기 기록 실패: {b.get('error')}"})
                emit("roam_result", trials[-1])
                continue
            bk = b.get("data") or {}
            back = engine.restore_args("P24", getattr(backend, "ctx", {}), bk)
            attempted = True
            r = backend.call("P24", "apply", args, "rule")
            if not r.get("ok"):
                rerr = _safe_restore(back)
                trials.append({"ap": c, "result": "failed", "message": f"옮기지 못함: {r.get('error')}{rerr}"})
                emit("roam_result", trials[-1])
                continue
            time.sleep(SETTLE_SEC * getattr(backend, "wait_scale", 1.0))
            m = backend.measure(metered)
            ok, msg = better(m, best, metered)
            if ok:
                best, best_ap = m, c
                trials.append({"ap": c, "result": "kept", "message": msg, **_m(m)})
            else:
                rerr = _safe_restore(back)
                trials.append({"ap": c, "result": "reverted", "message": f"{msg}{rerr}", **_m(m)})
            emit("roam_result", trials[-1])
    finally:
        # 옮겨 보거나 되돌리며 '이 공유기에만' 묶였으니 예외가 나더라도 풀어 둠
        if attempted or any(t["result"] != "failed" or "옮기지 못함" in t.get("message", "") for t in trials):
            worse = ({str(t["ap"].get("bssid") or "") for t in trials} | {str(cur.get("bssid") or "")}) \
                - {str(best_ap.get("bssid") or "")}
            try:
                rel = release(backend, best_ap.get("profile") or cur.get("profile"), best_ap.get("bssid"), worse, emit)
            except Exception:
                pass
    moved = best_ap is not cur
    if store:      # 속도 등급의 기준이 되는 기록 (modes/grade.py)
        rows = [{"ssid": cur.get("ssid"), "bssid": cur.get("bssid"), "down_mbps": base.get("down_mbps")}]
        rows += [{"ssid": t["ap"].get("ssid"), "bssid": t["ap"].get("bssid"), "down_mbps": t.get("down_mbps")}
                 for t in trials]
        try:
            store.save_speeds(rows, "roam")
        except Exception:
            pass
    rep = {"mode": "D", "moved": moved, "metered": metered, "candidates": cands, "trials": trials, "release": rel,
           "before": {"ap": cur, **_m(base)}, "after": {"ap": best_ap, **_m(best)},
           "duration_sec": round(time.monotonic() - t0, 1), "data_mb": round(getattr(backend, "used_mb", 0.0), 1)}
    if moved and not works(base, metered):
        rep["summary"] = f"인터넷이 안 되던 공유기에서 되는 공유기로 옮겼어요: {ap_text(best_ap)}"
    elif moved:
        rep["summary"] = f"더 좋은 공유기로 옮겼어요: {ap_text(best_ap)}"
    else:
        rep["summary"] = "지금 공유기가 가장 좋아요. 그대로 두었어요."
    emit("roam_done", rep)
    return rep


def release(backend, profile: str | None, keep: str | None, worse: set[str], emit) -> dict:
    """공유기를 고른 뒤 '이 공유기에만' 묶인 연결을 푼다. BSSID 목록으로 연결하면 그 연결 동안 드라이버가 다른 공유기로
    옮기지 못하고, 그 공유기가 나빠지면 끊어 버림 (학교 실제 PC 11/9: 넷닥을 돌린 뒤 5~20분 안에 끊김 3번).
    프로필로만 다시 연결해 Windows가 고르게 하고, 재 보니 더 느렸던 공유기를 골랐을 때만 고른 공유기로 다시 묶는다."""
    if not profile:
        return {"released": False, "why": "프로필 모름"}
    args = {"WifiProfile": profile}
    guid = (getattr(backend, "ctx", {}).get("adapter") or {}).get("guid")
    if guid:
        args["Guid"] = guid
    r = backend.call("P24", "release", args, "rule")
    now = str(((r.get("data") or {}).get("bssid")) or "").lower()
    keep = str(keep or "").lower()
    res = {"released": bool(r.get("ok")), "bssid": now, "kept": keep}
    if keep and now and now != keep and now in {w.lower() for w in worse}:
        back = backend.call("P24", "apply", args | {"Bssid": keep}, "rule")
        res |= {"released": False, "repinned": bool(back.get("ok")), "bssid": keep,
                "why": "Windows가 더 느렸던 공유기를 골라 고른 공유기로 다시 붙임 (그 대신 자동으로 옮겨 다니지는 않음)"}
    elif not r.get("ok"):
        res["why"] = str(r.get("error") or "묶음 풀기 실패")
    emit("roam_release", res)
    return res


def _m(m: dict) -> dict:
    return {"down_mbps": m.get("down_mbps"), "gw_ms": (m.get("idle_gw") or {}).get("median_ms"),
            "ext_ms": (m.get("idle_ext") or {}).get("median_ms"), "works": works(m, bool(m.get("metered")))}


# ---------------------------------------------------------------- A 모드 우회 (PC 밖 문제일 때 다른 공유기로)
DETOUR_ROOTS = ("C04", "C05", "C07")      # 공유기 응답 없음 / 공유기 너머 / 웹 실패: 다른 공유기로 가면 풀릴 수 있음


def should_detour(repair: dict, findings: list) -> bool:
    """A 모드가 고치지 못했고, 원인이 PC 밖(공유기·그 너머)이고, 와이파이에는 붙어 있을 때"""
    # ai_guide: AI가 PC 안의 원인(예: DNS 정책 규칙)을 짚음 → 다른 공유기로 가도 소용없음
    if not repair or repair.get("outcome") in ("resolved", "normal", "reboot", "ai_guide"):
        return False
    c2 = next((f for f in findings if f.id == "C02"), None)
    return (repair.get("after") or {}).get("root") in DETOUR_ROOTS and bool(c2 and c2.metrics.get("connected"))


def detour(findings: list, *, backend, emit, store=None) -> dict:
    """같은 이름의 다른 공유기·같은 공유기의 5GHz 와이파이에 붙어 보고, 인터넷이 되는(더 좋은) 곳에 남는다"""
    emit("auto_detour_start", {})
    rep = run_roam(findings, backend=backend, emit=emit, store=store)
    if rep.get("moved") and (rep.get("after") or {}).get("works"):
        rep["summary"] = f"다른 공유기로 옮겨 다시 연결했어요: {ap_text(rep['after']['ap'])}"
    return rep
