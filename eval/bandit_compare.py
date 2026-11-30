"""공유기 고르기 비교: 신호 기준(Windows처럼 가장 센 공유기) vs 밴딧. 강의실 수집 CSV로 (assist/collect.py)

방법 (강의실마다): 시행(공유기 하나를 1분 잰 묶음)을 시간순으로 앞·뒤 반으로 나눈다.
  앞 반(배우는 쪽)으로 각 방식이 고를 공유기를 정하고, 뒤 반(시험 쪽)에서 그 공유기가 실제로 낸 값을 본다.
  - 신호 기준: 앞 반에서 신호 평균이 가장 높은 공유기
  - 밴딧(안정·속도): 앞 반을 넷닥과 같은 식으로 넣었을 때(assist/collect.import_csv) 점수 평균이 가장 높은 공유기
  - 나중에 보니 최고: 뒤 반에서 속도 평균이 가장 높았던 공유기 (어떤 방식도 미리 알 수 없는 값, 기준선)
  수집 둘이 겹친 구간(collect.trials overlap)은 뺀다. 표본이 작으면 결과는 참고용이라고 적는다.

  python eval\\bandit_compare.py                         campus_data\\wifi_log_v2.csv (11/27 새 측정 방식)
  python eval\\bandit_compare.py --csv campus_data\\wifi_log.csv   11/27 전 기록
  python eval\\bandit_compare.py --csv 합친파일.csv       팀원 데이터를 합친 파일
결과: eval/results/bandit_<시각>/summary.md
"""
from __future__ import annotations

import argparse
import statistics
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from assist import bandit, collect  # noqa: E402

MIN_TRIALS = 6          # 강의실 시행이 이보다 적으면 비교하지 않음


def _f(x):
    return collect._num(x)


def ap_stats(ts: list[dict]) -> dict[str, dict]:
    """공유기마다: 속도 평균, 신호 평균, 연결 유지, 지연 중앙값, 시행 수"""
    out: dict[str, dict] = {}
    for t in ts:
        rows = [r for r in t["rows"] if (r.get("틱") or "").strip()]
        ok = [r for r in rows if r.get("연결") == "성공"]
        e = out.setdefault(t["bssid"], {"speed": [], "signal": [], "rtt": [], "ticks": 0, "ok": 0, "trials": 0,
                                        "band": ""})
        e["trials"] += 1
        e["ticks"] += len(rows)
        e["ok"] += len(ok)
        e["band"] = e["band"] or next((r.get("대역") for r in t["rows"] if r.get("대역")), "")
        e["speed"] += [v for v in (_f(r.get("속도(Mbps)")) for r in ok) if v is not None]
        e["signal"] += [v for v in (_f(r.get("신호(%)")) for r in ok) if v is not None]
        e["rtt"] += [v for v in (_f(r.get("지연(ms)")) for r in ok) if v is not None]
    for e in out.values():
        e["speed_avg"] = statistics.mean(e["speed"]) if e["speed"] else None
        e["signal_avg"] = statistics.mean(e["signal"]) if e["signal"] else None
        e["keep"] = e["ok"] / e["ticks"] if e["ticks"] else 0.0
        e["rtt_med"] = statistics.median(e["rtt"]) if e["rtt"] else None
    return out


def obs_of(ts: list[dict]) -> list[dict]:
    """넷닥이 가져올 때와 같은 밴딧 기록 (assist/collect.import_csv와 같은 점수)"""
    import math
    obs = []
    for t in ts:
        try:
            when = datetime.fromisoformat(f"{t['date']}T{t['time']}")
        except ValueError:
            continue
        s = collect.trial_scores(t)
        base = {"bssid": t["bssid"], "weight": 1.0, "period": bandit.period_of(when), "created_at": when.isoformat()}
        obs.append(base | {"goal": "stable", "reward": s["stable"], "down_mbps": None})
        if s["down"] is not None:
            obs.append(base | {"goal": "fast", "reward": 1 - math.exp(-s["down"] / 40), "down_mbps": s["down"]})
    return obs


def compare_room(ts: list[dict]) -> dict:
    ts = sorted(ts, key=lambda t: (t["date"], t["time"], t["first"]))
    half = len(ts) // 2
    train, test = ts[:half], ts[half:]
    tr, te = ap_stats(train), ap_stats(test)
    now = datetime.fromisoformat(f"{test[0]['date']}T{test[0]['time']}")
    obs = obs_of(train)
    picks = {}
    sig = [(e["signal_avg"], b) for b, e in tr.items() if e["signal_avg"] is not None]
    picks["신호 기준 (Windows처럼)"] = max(sig)[1] if sig else None
    for goal, name in (("stable", "밴딧 · 안정"), ("fast", "밴딧 · 속도")):
        post = bandit.posterior(obs, goal, now)
        picks[name] = max(post.items(), key=lambda kv: kv[1]["mean"])[0] if post else None
    best = [(e["speed_avg"], b) for b, e in te.items() if e["speed_avg"] is not None]
    picks["나중에 보니 최고 (기준선)"] = max(best)[1] if best else None
    return {"train": len(train), "test": len(test), "picks": picks, "test_stats": te, "train_stats": tr}


def fmt(x, unit="", d=0):
    return "-" if x is None else f"{x:.{d}f}{unit}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(ROOT / "campus_data" / "wifi_log_v2.csv"))
    a = ap.parse_args()
    path = Path(a.csv)
    ts = [t for t in collect.trials(path) if not t["overlap"] and t["place"] and t["bssid"]]
    by_room: dict[str, list[dict]] = {}
    for t in ts:
        by_room.setdefault(t["place"], []).append(t)
    lines = ["# 공유기 고르기 비교: 신호 기준 vs 밴딧", "",
             f"- 시각: {datetime.now():%Y-%m-%d %H:%M}, 자료: `{path.name}` (수집이 겹친 구간 뺌)",
             "- 방법: 강의실마다 시행을 시간순 앞·뒤 반으로 나눔. 앞 반으로 고르고 뒤 반의 실제 값으로 채점", ""]
    for room, rts in sorted(by_room.items()):
        if len(rts) < MIN_TRIALS:
            lines += [f"## {room}", "", f"시행 {len(rts)}개로 적어서 비교하지 않음", ""]
            continue
        r = compare_room(rts)
        te = r["test_stats"]
        lines += [f"## {room}", "", f"배우는 쪽 시행 {r['train']}개, 시험 쪽 {r['test']}개", "",
                  "| 방식 | 고른 공유기 | 대역 | 시험 쪽 속도 평균 | 연결 유지 | 지연 중앙값 |", "|---|---|---|---|---|---|"]
        for name, b in r["picks"].items():
            e = te.get(b) if b else None
            if e is None:
                lines.append(f"| {name} | {b or '-'} | - | 시험 쪽에 기록 없음 | - | - |")
                continue
            lines.append(f"| {name} | {b} | {e['band']} | {fmt(e['speed_avg'], 'Mbps', 1)} | {e['keep']:.0%} | "
                         f"{fmt(e['rtt_med'], 'ms')} |")
        lines += ["", "공유기별 (시험 쪽)", "", "| 공유기 | 대역 | 시행 | 속도 평균 | 신호 평균 | 연결 유지 |", "|---|---|---|---|---|---|"]
        for b, e in sorted(te.items(), key=lambda kv: -(kv[1]["speed_avg"] or 0)):
            lines.append(f"| {b} | {e['band']} | {e['trials']} | {fmt(e['speed_avg'], 'Mbps', 1)} | "
                         f"{fmt(e['signal_avg'], '%')} | {e['keep']:.0%} |")
        lines.append("")
    lines += ["읽는 법: 시험 쪽 값은 그 공유기에 실제로 붙어 잰 값. '나중에 보니 최고'는 미리 알 수 없는 기준선이라,",
              "각 방식이 이것에 얼마나 가까운지를 본다. 강의실·시간대가 적으면 참고용."]
    out = ROOT / "eval" / "results" / datetime.now().strftime("bandit_%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    print(f"\n결과: {out / 'summary.md'}")


if __name__ == "__main__":
    main()
