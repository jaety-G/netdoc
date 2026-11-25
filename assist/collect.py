"""강의실 와이파이 수집. 한 사이클 = 시행 5번, 시행마다 공유기 하나에 1분 동안 5초마다 기록 (관리자 권한 필요).

화면: 비서 탭 '공유기 데이터 모으기'의 두 버튼 (멈출 때까지 사이클 반복, server/assist_api.py /api/assist/collect).
명령줄:
  python -m assist.collect 아리관303호            상위 5개 찾기: 시행마다 새로 스캔해 ANYANG_UNIV 중 고르는 기준 1순위에 연결
                                                  (신호 50% 미만 제외 → 5GHz 먼저 → 같은 대역은 신호 센 순서.
                                                   이번 사이클에 이미 잰 것은 빼고, 연결이 안 되면 다음 순위)
  python -m assist.collect 아리관303호 --fixed    상위 5개 쌓기: 그동안 모은 기록으로 고른 상위 5개에만 연결해 잰다
  python -m assist.collect 아리관303호 --rank     순위만 보여 줌 (측정 안 함)
  --pc 이름                                       기록의 PC 칸 (기본: Windows). 팀원마다 다르게 적으면 합칠 때 구분됨
Windows 전용 (11/25 정함): 맥은 특정 공유기에 붙어 있게 하는 공개 기능이 없어서 수집하지 않는다.

순위 점수 (100점, 11/24 정함) = 속도 x 0.5 + 신호 x 0.25 + 연결 유지 x 0.25
  속도 = 속도 평균을 그 장소에서 가장 빠른 공유기에 견준 비율(%), 신호 = 성공한 틱의 신호 평균(%),
  연결 유지 = 그 공유기 기록 중 성공한 틱 비율(%)

기록: 기록 폴더/campus_data/wifi_log.csv 에 이어 쓴다 (엑셀에서 바로 열림). 한 줄 = 한 틱.
  날짜, 시각(시:분), 장소, 시행, bssid, 신호(%), rssi(dBm), 속도(Mbps), 채널, 대역, 채널 사용률(%), 접속 기기 수, 틱, 받은 MB, 연결, PC,
  지연(ms), 흔들림(ms), 손실(%)
- PC: 잰 컴퓨터 (무선 카드마다 속도가 달라서 합칠 때 구분용)
- 연결: 성공 / 실패(연결이 안 됨, 틱 칸 빈칸) / 옮겨짐(측정 중 Windows가 다른 공유기로 옮김, 두 공유기 값이 섞여 측정값은 비움)
  / 인터넷 안 됨(공유기에는 붙었는데 속도를 하나도 못 받음, 11/25. 두 틱 연속이면 그 공유기는 그만 재고 다음으로)
- 지연·흔들림·손실 (11/25): 틱마다 속도를 재기 전에 공유기(기본 게이트웨이)에 5번 응답 (약 1초, 데이터 거의 안 씀).
  밴딧의 '안정' 점수를 넷닥이 쓰는 식(assist/quality.py) 그대로 만들려고. 11/25 전 파일은 열 때 빈칸 3개를 붙여 맞춘다 (.bak 백업)
- 신호: 연결된 공유기의 지금 신호 (Windows 연결 정보). 실패 줄은 스캔 때 신호
- 속도: 틱마다 Cloudflare에서 최대 3초 동안 4줄로 받아 잰다 (줄마다 5MB 이하). 연결 준비 시간이 들어가 실제보다 조금 낮게 나옴
- 채널 사용률·접속 기기 수: 공유기가 스스로 알리는 값 (BSS Load). 알리지 않는 공유기는 빈칸
연결 바꾸기는 gateway의 P24(저장된 프로필 + 공유기 주소)로만 하고, 끝나면(중간에 멈춰도) 고정을 풀어 Windows에 맡긴다.
"""
from __future__ import annotations

import base64
import csv
import statistics
import sys
import threading
import time
import urllib.request
from collections import deque
from datetime import datetime
from pathlib import Path

import netdoc_paths
from checks.c02_wifi import band_of, channel_of

SSID = "ANYANG_UNIV"
TRIALS = 5
MIN_SIGNAL = 50               # 상위 5개 찾기: 이보다 약한 공유기는 연결하지 않음
TRIES = 3                     # 상위 5개 찾기: 시행 하나에서 연결을 시도할 공유기 수 (안 되면 다음 순위)
MEASURE_SEC = 60
TICK_SEC = 5
SETTLE_SEC = 3                 # 연결을 바꾼 뒤 IP를 다시 받을 때까지
SPEED_SEC, SPEED_STREAMS, SPEED_MB = 3, 4, 5
URL = "https://speed.cloudflare.com/__down?bytes=%d"
OUT = netdoc_paths.DATA / "campus_data" / "wifi_log.csv"
OLD_HEAD = ["날짜", "시각", "장소", "시행", "bssid", "신호(%)", "rssi(dBm)", "속도(Mbps)", "채널", "대역",
            "채널 사용률(%)", "접속 기기 수", "틱", "받은 MB", "연결", "PC"]
HEAD = OLD_HEAD + ["지연(ms)", "흔들림(ms)", "손실(%)"]
NO_NET_STOP = 2                # '인터넷 안 됨'이 이만큼 연속이면 그 공유기는 그만
PC_DEFAULT = "Windows"
SPEED_ERR = [""]               # 마지막 속도 측정 실패 이유 (인증서·방화벽 문제 등을 알리려고)


def bss_load(ies_b64: str | None) -> tuple[int | None, int | None]:
    """공유기 정보 묶음(IE)에서 BSS Load(번호 11): (접속 기기 수, 채널 사용률 %)"""
    ies = base64.b64decode(ies_b64 or "")
    i = 0
    while i + 2 <= len(ies):
        eid, ln = ies[i], ies[i + 1]
        body = ies[i + 2:i + 2 + ln]
        if eid == 11 and len(body) >= 3:
            return body[0] | body[1] << 8, round(body[2] / 255 * 100)
        i += 2 + ln
    return None, None


def speed_mbps() -> tuple[float | None, int]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    got = [0]
    lock = threading.Lock()
    t0 = time.perf_counter()
    end = t0 + SPEED_SEC

    def one():
        try:
            req = urllib.request.Request(URL % (SPEED_MB * 1_000_000), headers={"User-Agent": "NetDoc"})
            with opener.open(req, timeout=SPEED_SEC + 2) as r:
                while time.perf_counter() < end:
                    b = r.read(65536)
                    if not b:
                        break
                    with lock:
                        got[0] += len(b)
        except Exception as e:
            SPEED_ERR[0] = f"{type(e).__name__}: {e}"[:160]

    ts = [threading.Thread(target=one, daemon=True) for _ in range(SPEED_STREAMS)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(SPEED_SEC + 3)
    dt = time.perf_counter() - t0
    return (round(got[0] * 8 / dt / 1e6, 1) if got[0] else None), got[0]


def read(net, fresh: bool) -> dict:
    """주변 공유기 + 지금 연결: gateway의 bssid.ps1"""
    return net.gw.run("bssids", Scan=1 if fresh else 0, Ies=1).data or {}


def open_net():
    if sys.platform != "win32":
        raise RuntimeError("Windows에서만 모을 수 있어요")
    from .net import LiveNet
    return LiveNet()


def school_aps(net) -> list[dict]:
    """새로 스캔한 ANYANG_UNIV 공유기, 신호 센 순서 (같은 주소는 한 번)"""
    raw = read(net, True)
    seen, out = set(), []
    for b in sorted(raw.get("bss") or [], key=lambda b: -int(b.get("quality") or 0)):
        k = str(b.get("bssid") or "").lower()
        if b.get("ssid") == SSID and k and k not in seen:
            seen.add(k)
            out.append(b | {"bssid": k})
    return out


def upgrade(path: Path) -> bool:
    """11/25 전 칸(OLD_HEAD)의 파일이면 백업을 남기고 새 칸(빈칸)을 붙인다. 반환: 지금 칸(HEAD)으로 쓸 수 있는지"""
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    head = rows[0] if rows else []
    if head == HEAD:
        return True
    if head != OLD_HEAD:
        return False
    bak = path.with_name(path.name + ".bak")
    if not bak.exists():
        bak.write_bytes(path.read_bytes())
    extra = [""] * (len(HEAD) - len(OLD_HEAD))
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(HEAD)
        w.writerows(r + extra for r in rows[1:])
    return True


def ping(net) -> dict:
    """공유기에 5번 응답 (약 1초). 잴 수 없는 와이파이(시험용 가짜)면 빈 값"""
    probe = getattr(net, "probe", None)
    if probe is None:
        return {}
    try:
        return probe(count=5)
    except Exception:
        return {}


def ranking(place: str, path: Path | None = None) -> list[dict]:
    """그 장소의 기록으로 공유기 순위: 점수 = 속도 x 0.5 + 신호 x 0.25 + 연결 유지 x 0.25 (모두 0~100)"""
    path = path or OUT
    by: dict[str, list[dict]] = {}
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if r["장소"] == place:
                    by.setdefault(r["bssid"], []).append(r)
    out = []
    for bssid, rows in by.items():
        ok = [r for r in rows if r.get("연결", "성공") == "성공" and r["속도(Mbps)"]]
        sig = [float(r["신호(%)"]) for r in ok if r["신호(%)"]]
        out.append({"bssid": bssid, "speed": statistics.mean(float(r["속도(Mbps)"]) for r in ok) if ok else 0.0,
                    "signal": statistics.mean(sig) if sig else 0.0, "keep": len(ok) / len(rows), "rows": len(rows),
                    "band": next((r["대역"] for r in rows if r["대역"]), ""),
                    "channel": next((r["채널"] for r in rows if r["채널"]), "")})
    top = max((x["speed"] for x in out), default=0.0) or 1.0
    for x in out:
        x["score"] = round(x["speed"] / top * 100 * 0.5 + x["signal"] * 0.25 + x["keep"] * 100 * 0.25, 1)
    return sorted(out, key=lambda x: -x["score"])


def show_ranking(rank: list[dict], log=print) -> None:
    for n, x in enumerate(rank, 1):
        mark = "  <- 수집 대상" if n <= TRIALS else ""
        log(f"  {n:>2}. {x['bssid']}  점수 {x['score']:>5}  속도 평균 {x['speed']:>6.1f} Mbps  "
            f"신호 평균 {x['signal']:>3.0f}%  연결 유지 {x['keep']:.0%} ({x['rows']}줄)  채널 {x['channel']}{mark}")


def main(place: str, fixed: bool = False, *, net=None, log=print, stop: threading.Event | None = None,
         pc: str = PC_DEFAULT) -> int:
    """한 사이클. stop이 켜지면 바로 멈추고 고정을 푼다. 0 = 끝까지(또는 멈춤), 1 = 할 수 없음"""
    stop = stop or threading.Event()
    targets: list[str] = []
    if fixed:
        rank = ranking(place)
        if not rank:
            log(f"{place} 기록이 없습니다. 먼저 '상위 5개 찾기'로 모아 주세요")
            return 1
        log(f"{place}: 그동안 모은 기록으로 고른 순위")
        show_ranking(rank, log)
        targets = [x["bssid"] for x in rank[:TRIALS]]
    if net is None:
        net = open_net()
    OUT.parent.mkdir(parents=True, exist_ok=True)
    new = not OUT.exists()
    if not new:
        with OUT.open(encoding="utf-8-sig", newline="") as f:
            if next(csv.reader(f), []) != HEAD:      # 칸이 다른 옛 파일에 이어 쓰면 칸이 어긋남
                log(f"{OUT}의 칸이 지금 형식과 다릅니다. 파일 이름을 바꿔 두고 다시 실행해 주세요")
                return 1
    total = 0
    done: set[str] = set()
    with OUT.open("a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(HEAD)

        def write(trial, bssid, signal, rssi, mbps, freq, util, sta, tick, nbytes, result):
            now = datetime.now()
            w.writerow([now.strftime("%Y-%m-%d"), now.strftime("%H:%M"), place, trial, bssid, signal, rssi, mbps,
                        channel_of(freq), band_of(freq), util, sta, tick, round(nbytes / 1e6, 1), result, pc])
            f.flush()
            return now.strftime("%H:%M")

        try:
            for trial in range(1, (len(targets) if fixed else TRIALS) + 1):
                if stop.is_set():
                    break
                aps = school_aps(net)
                if fixed:      # 정해 둔 공유기만. 안 보이면 주소만으로 시도 (실패로 기록됨)
                    cand = [a for a in aps if a["bssid"] == targets[trial - 1]] or [{"bssid": targets[trial - 1]}]
                else:          # 고르는 기준(11/24 실측): 신호 50% 미만 제외 → 5GHz 먼저 → 같은 대역은 신호 센 순서
                    cand = sorted((a for a in aps if a["bssid"] not in done and int(a.get("quality") or 0) >= MIN_SIGNAL),
                                  key=lambda a: (band_of(a.get("freq_khz")) == "2.4GHz", -int(a.get("quality") or 0)))[:TRIES]
                if not cand:
                    log(f"[{trial}] 연결할 {SSID} 공유기가 없습니다")
                    continue
                for ap in cand:
                    if stop.is_set():
                        break
                    bssid = ap["bssid"]
                    done.add(bssid)
                    sta, util = bss_load(ap.get("ies"))
                    r = net.connect(bssid, SSID)
                    if not r["ok"]:
                        write(trial, bssid, ap.get("quality"), ap.get("rssi"), None, ap.get("freq_khz"), util, sta,
                              None, 0, "실패")
                        log(f"[{trial}] {bssid} 연결 실패: {r.get('error') or r.get('bssid')}")
                        continue
                    stop.wait(SETTLE_SEC)
                    log(f"[{trial}] {bssid} 연결 (스캔 신호 {ap.get('quality')}%), {MEASURE_SEC}초 측정")
                    kept = 0
                    for tick in range(1, MEASURE_SEC // TICK_SEC + 1):
                        if stop.is_set():
                            break
                        t = time.monotonic()
                        mbps, nbytes = speed_mbps()
                        total += nbytes
                        if mbps is None:
                            log(f"  속도 측정 실패: {SPEED_ERR[0] or '받은 데이터 없음'}")
                        d = read(net, False)
                        cur = d.get("current") or {}
                        now_bssid = str(cur.get("bssid") or "").lower()
                        me = next((b for b in d.get("bss") or [] if str(b.get("bssid") or "").lower() == bssid), ap)
                        sta, util = bss_load(me.get("ies"))
                        if now_bssid != bssid:      # 측정 중 옮겨짐: 두 공유기 값이 섞이므로 측정값은 비움
                            hm = write(trial, bssid, None, None, None, me.get("freq_khz"), None, None, tick, nbytes,
                                       "옮겨짐")
                            log(f"  {hm} 틱{tick:>2}  연결이 {now_bssid or '끊김'}으로 바뀜")
                        else:
                            kept += 1
                            hm = write(trial, bssid, cur.get("quality"), me.get("rssi"), mbps, me.get("freq_khz"),
                                       util, sta, tick, nbytes, "성공")
                            log(f"  {hm} 틱{tick:>2}  신호 {cur.get('quality')}%  속도 {mbps} Mbps  "
                                f"채널 {channel_of(me.get('freq_khz'))}  사용률 {util}%  기기 {sta}")
                        stop.wait(max(0.0, TICK_SEC - (time.monotonic() - t)))
                    if kept:            # 1분 내내 다른 공유기로 옮겨져 있었으면 연결이 안 된 것으로 보고 다음 순위
                        break
        finally:
            rel = net.release(SSID)
            log(f"고정 풀기: {'됨' if rel['ok'] else '실패 ' + rel.get('error', '')}  (지금 {rel.get('bssid')})")
    log(f"기록: {OUT}  (받은 데이터 {total / 1e6:.0f}MB)")
    return 0


class Collector:
    """화면 버튼용: 멈추기를 누를 때까지 사이클을 반복 (한 번에 하나)"""

    def __init__(self):
        self.stop_ev = threading.Event()
        self.thread: threading.Thread | None = None
        self.lines: deque[str] = deque(maxlen=200)
        self.place = ""
        self.fixed = False
        self.cycle = 0

    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def start(self, net, place: str, fixed: bool) -> None:
        if self.running():
            raise RuntimeError("이미 모으는 중이에요")
        self.stop_ev = threading.Event()
        self.place, self.fixed, self.cycle = place, fixed, 0
        self.lines.clear()

        def loop():
            while not self.stop_ev.is_set():
                self.cycle += 1
                self.lines.append(f"===== 사이클 {self.cycle} 시작 {datetime.now():%H:%M} =====")
                try:
                    if main(place, fixed, net=net, log=self.lines.append, stop=self.stop_ev):
                        break
                except Exception as e:
                    self.lines.append(f"오류: {type(e).__name__}: {e}")
                    break
            self.lines.append(f"===== 끝 {datetime.now():%H:%M} =====")

        self.thread = threading.Thread(target=loop, name="collect", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.stop_ev.set()

    def view(self, place: str | None = None) -> dict:
        p = place or self.place
        return {"running": self.running(), "stopping": self.running() and self.stop_ev.is_set(), "place": self.place,
                "fixed": self.fixed, "cycle": self.cycle, "lines": list(self.lines)[-40:],
                "ranking": ranking(p) if p else [], "top": TRIALS}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(prog="python -m assist.collect", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("place")
    ap.add_argument("--fixed", action="store_true")
    ap.add_argument("--rank", action="store_true")
    ap.add_argument("--pc", default=PC_DEFAULT)
    a = ap.parse_args()
    if a.rank:
        r = ranking(a.place)
        print(f"{a.place}: 기록 {sum(x['rows'] for x in r)}줄" if r else f"{a.place} 기록이 없습니다")
        show_ranking(r)
        sys.exit(0)
    sys.exit(main(a.place, fixed=a.fixed, pc=a.pc.strip()[:20] or PC_DEFAULT))
