"""학교 가상 캠퍼스 모델 만들기 (11/27). 직접 모은 기록 → assist/campus_model.json (assist/campusnet.py가 읽음).

  python -m assist.campus_build          campus_data/의 wifi_log.csv, wifi_log_v2.csv, bssid_scan_mac.csv로 다시 만듦

강의실: 아리관301·306·607호 (사용자가 정함). 공유기마다
  - 신호(%): 우리가 붙어서 잰 Windows 신호 평균, 없으면 팀원 맥 스캔 RSSI를 %로 (둘 다 있는 공유기로 맞춘 직선)
  - 보이는 비율: 팀원 스캔에서 상위 10개 안에 든 비율 (스캔은 센 10개까지만 적혀 있어 약한 공유기는 덜 보인 것처럼 나옴)
  - 틱: 실제로 잰 5초 기록 [연결 결과, latency, jitter, packet loss, 속도] 를 시간대(오전·오후·저녁)별로. 가상 캠퍼스는 여기서 하나씩 뽑아 돌려줌
연결 직후 첫 틱은 뺌 (막 바꾼 직후라 공유기 탓이 아님). 기록 없는 공유기는 틱 없이 신호만 (가상 캠퍼스가 같은 강의실 기록을 빌려 씀).
"""
from __future__ import annotations

import csv
import json
import statistics
from collections import defaultdict
from pathlib import Path

import netdoc_paths

ROOMS = ("아리관301호", "아리관306호", "아리관607호")
OUT = Path(__file__).with_name("campus_model.json")
MIN_VISIBLE = 0.05            # 스캔에서 이보다 드물게 보인 공유기는 뺌 (우리가 잰 공유기는 남김)


def _num(x):
    try:
        return float(x) if str(x).strip() != "" else None
    except ValueError:
        return None


def _period(hhmm: str) -> str:
    h = int((hhmm or "0:0").split(":")[0])
    return "오전" if h < 12 else ("오후" if h < 18 else "저녁")


def _band(bssid: str, logged: str | None) -> tuple[str, int]:
    """대역·채널. 잰 기록이 있으면 그대로, 없으면 BSSID 끝자리 (같은 공유기의 …8 = 2.4GHz, …c = 5GHz, 우리 기록에서 확인)"""
    if logged:
        b, ch = logged.split("|")
        return b, int(float(ch or 0)) or (6 if b == "2.4GHz" else 36)
    return ("2.4GHz", 6) if bssid[-1] == "8" else ("5GHz", 36)


def build(data_dir: Path | None = None) -> dict:
    d = data_dir or netdoc_paths.DATA / "campus_data"
    sig: dict = defaultdict(list)
    band: dict = {}
    ticks: dict = defaultdict(lambda: defaultdict(list))
    for fn in ("wifi_log.csv", "wifi_log_v2.csv"):
        p = d / fn
        if not p.exists():
            continue
        with p.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                room, b = r["장소"], r["bssid"].lower()
                if room not in ROOMS or (r.get("틱") or "").strip() == "1":
                    continue
                if r.get("대역"):
                    band[b] = f"{r['대역']}|{r.get('채널') or ''}"
                if r["연결"] == "성공" and _num(r["신호(%)"]) is not None:
                    sig[(room, b)].append(_num(r["신호(%)"]))
                ticks[(room, b)][_period(r["시각"])].append(
                    [r["연결"], _num(r.get("지연(ms)")), _num(r.get("흔들림(ms)")),
                     None if _num(r.get("손실(%)")) is None else _num(r["손실(%)"]) / 100, _num(r["속도(Mbps)"])])
    scans: dict = defaultdict(set)
    seen: dict = defaultdict(set)
    rssi: dict = defaultdict(list)
    sp = d / "bssid_scan_mac.csv"
    if sp.exists():
        with sp.open(encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if r["장소"] in ROOMS:
                    scans[r["장소"]].add(r["스캔 번호"])
                    seen[(r["장소"], r["bssid"])].add(r["스캔 번호"])
                    rssi[(r["장소"], r["bssid"])].append(int(r["rssi(dBm)"]))
    # 맥 RSSI → Windows 신호(%): 둘 다 있는 공유기로 직선 맞추기 (그냥 2 x (RSSI + 100)이면 잰 공유기보다 세 보임)
    pairs = [(statistics.mean(rssi[k]), statistics.mean(sig[k])) for k in rssi if sig.get(k)]
    if len(pairs) >= 3:
        mx, my = statistics.mean(x for x, _ in pairs), statistics.mean(y for _, y in pairs)
        sxx = sum((x - mx) ** 2 for x, _ in pairs) or 1.0
        slope = sum((x - mx) * (y - my) for x, y in pairs) / sxx
        conv = lambda r: my + slope * (r - mx)      # noqa: E731
    else:
        conv = lambda r: 2 * (r + 100)              # noqa: E731
    model = {"rooms": {}, "note": "assist/campus_build.py로 만든 파일. 직접 모은 기록에서 뽑음",
             "rssi_to_signal": [round(p, 1) for p in ((my, slope, mx) if len(pairs) >= 3 else ())]}
    for room in ROOMS:
        keys = {b for (rm, b) in ticks if rm == room} | {b for (rm, b) in seen if rm == room}
        aps = []
        for b in sorted(keys):
            vis = len(seen.get((room, b), ())) / max(1, len(scans.get(room, ())))
            measured = (room, b) in ticks
            if not measured and vis < MIN_VISIBLE:
                continue
            if sig.get((room, b)):
                q = statistics.mean(sig[(room, b)])
            elif rssi.get((room, b)):
                q = max(1.0, min(100.0, conv(statistics.mean(rssi[(room, b)]))))
            else:
                continue
            bd, ch = _band(b, band.get(b))
            aps.append({"bssid": b, "ssid": "ANYANG_UNIV", "band": bd, "channel": ch, "quality": round(q),
                        "visible": round(vis if scans.get(room) else 1.0, 2), "measured": measured,
                        "ticks": {k: v for k, v in ticks.get((room, b), {}).items()}})
        model["rooms"][room] = {"aps": aps}
    return model


if __name__ == "__main__":
    m = build()
    OUT.write_text(json.dumps(m, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    for room, v in m["rooms"].items():
        n = sum(len(t) for a in v["aps"] for t in a["ticks"].values())
        print(f"{room}: 공유기 {len(v['aps'])}개 (잰 것 {sum(a['measured'] for a in v['aps'])}개), 틱 {n}개")
    print(OUT, OUT.stat().st_size // 1024, "KB")
