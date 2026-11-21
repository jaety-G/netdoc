"""기록 저장소 (SQLite). 검사 결과·진단·실행 명령(감사 로그)을 남긴다.

actions·comparisons 표는 3단계 처방 엔진에서 쓴다.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

import netdoc_paths

DEFAULT_PATH = netdoc_paths.DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, mode TEXT, started_at TEXT, ended_at TEXT,
    duration_ms INTEGER, overall TEXT, raw_dir TEXT, notes TEXT
);
CREATE TABLE IF NOT EXISTS findings (
    run_id TEXT, check_id TEXT, status TEXT, summary TEXT, evidence TEXT,
    metrics TEXT, raw_ref TEXT, duration_ms INTEGER,
    PRIMARY KEY (run_id, check_id)
);
CREATE TABLE IF NOT EXISTS diagnoses (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, source TEXT,      -- rule / llm / final
    ok INTEGER, rule_only INTEGER, result TEXT, warnings TEXT, errors TEXT,
    raw_text TEXT, attempts INTEGER, duration_ms INTEGER, model TEXT, stats TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, time TEXT, cmd TEXT, args TEXT,
    requester TEXT, kind TEXT, approved INTEGER, ok INTEGER, rc INTEGER, duration_ms INTEGER, error TEXT
);
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, rx_id TEXT, approved INTEGER,
    backup TEXT, result TEXT, rolled_back INTEGER, created_at TEXT
);
CREATE TABLE IF NOT EXISTS comparisons (
    id INTEGER PRIMARY KEY AUTOINCREMENT, before_run TEXT, after_run TEXT, data TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS speeds (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ssid TEXT, bssid TEXT, down_mbps REAL, source TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS places (
    id INTEGER PRIMARY KEY AUTOINCREMENT, place TEXT, created_at TEXT, ssid TEXT, bssid TEXT, quality INTEGER,
    down_mbps REAL, gw_ms REAL, school_quality INTEGER, aps INTEGER, fingerprint TEXT, aps_info TEXT
);
CREATE TABLE IF NOT EXISTS ai_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, purpose TEXT, source TEXT, model TEXT, ms INTEGER,
    ok INTEGER, error TEXT, fallback TEXT
);
CREATE INDEX IF NOT EXISTS idx_diag_run ON diagnoses(run_id);
CREATE INDEX IF NOT EXISTS idx_speeds_ssid ON speeds(ssid, created_at);
"""


def _j(x) -> str:
    return json.dumps(x, ensure_ascii=False)


class Store:
    def __init__(self, path: str | Path = DEFAULT_PATH):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(places)")}
        if "aps_info" not in cols:           # 11/16 이전 기록: 주변 공유기 이름·채널 칸 추가
            self._db.execute("ALTER TABLE places ADD COLUMN aps_info TEXT")
        self._db.commit()

    def close(self):
        self._db.close()

    def save_run(self, run, overall: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?,?)",
                (run.run_id, run.mode, run.started_at, run.ended_at, run.duration_ms, overall, run.raw_dir,
                 _j(run.notes)))
            for f in run.findings:
                self._db.execute(
                    "INSERT OR REPLACE INTO findings VALUES (?,?,?,?,?,?,?,?)",
                    (run.run_id, f.id, f.status.value, f.summary, f.evidence, _j(f.metrics), f.raw_ref, f.duration_ms))

        self.save_audit(run.run_id, run.audit)

    def save_audit(self, run_id: str, entries: list[dict]) -> None:
        with self._lock, self._db:
            for a in entries:
                approved = a.get("approved")
                self._db.execute(
                    "INSERT INTO audit (run_id,time,cmd,args,requester,kind,approved,ok,rc,duration_ms,error) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (run_id, a.get("time"), a.get("cmd"),
                     _j(a.get("args", {}) | ({"chosen_by": a["chosen_by"]} if a.get("chosen_by") else {})),
                     a.get("requester"), a.get("kind", "read"), None if approved is None else int(approved),
                     int(bool(a.get("ok"))), a.get("rc"), a.get("duration_ms"), a.get("error", "")))

    def save_action(self, run_id: str, rx_id: str, *, approved: bool, backup, result, rolled_back: bool) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO actions (run_id,rx_id,approved,backup,result,rolled_back,created_at) VALUES (?,?,?,?,?,?,?)",
                (run_id, rx_id, int(approved), _j(backup), _j(result), int(rolled_back),
                 datetime.now().isoformat(timespec="seconds")))

    def save_ai_call(self, c: dict) -> None:
        """AI 호출 하나 (ai/gemini.py HybridClient → ai/usage.py): 어느 AI가, 무슨 일에, 몇 ms, 성공했는지"""
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO ai_calls (created_at,purpose,source,model,ms,ok,error,fallback) VALUES (?,?,?,?,?,?,?,?)",
                (datetime.now().isoformat(timespec="seconds"), c.get("purpose") or "", c.get("source") or "",
                 c.get("model") or "", int(c.get("ms") or 0), 1 if c.get("ok") else 0, c.get("error") or "",
                 c.get("fallback") or ""))

    def ai_usage(self, recent: int = 10) -> dict:
        """개발 도구의 'AI 사용 집계': Gemini·로컬 각각 횟수, 성공, 평균 시간, 로컬로 넘긴 이유, 최근 호출"""
        with self._lock:
            rows = [dict(r) for r in self._db.execute("SELECT * FROM ai_calls ORDER BY id").fetchall()]
        out = {"total": len(rows), "by_source": {}, "fallbacks": {}, "by_purpose": {}, "recent": rows[-recent:][::-1]}
        for src in ("gemini", "local"):
            rs = [r for r in rows if r["source"] == src]
            ok = [r for r in rs if r["ok"]]
            out["by_source"][src] = {"calls": len(rs), "ok": len(ok),
                                     "avg_ms": int(sum(r["ms"] for r in ok) / len(ok)) if ok else None,
                                     "models": sorted({r["model"] for r in rs if r["model"]})}
        for r in rows:
            if r["source"] == "local" and r["fallback"]:
                out["fallbacks"][r["fallback"]] = out["fallbacks"].get(r["fallback"], 0) + 1
            p = out["by_purpose"].setdefault(r["purpose"] or "", {"gemini": 0, "local": 0})
            if r["source"] in p and r["ok"]:
                p[r["source"]] += 1
        done = out["by_source"]["gemini"]["ok"] + out["by_source"]["local"]["ok"]
        out["gemini_share"] = round(out["by_source"]["gemini"]["ok"] / done * 100) if done else None
        return out

    def save_speeds(self, rows: list[dict], source: str) -> None:
        """이 와이파이에서 실제로 잰 다운로드 속도 (속도 등급의 기준, modes/grade.py)"""
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock, self._db:
            self._db.executemany(
                "INSERT INTO speeds (ssid,bssid,down_mbps,source,created_at) VALUES (?,?,?,?,?)",
                [(r.get("ssid"), str(r.get("bssid") or "").lower(), r["down_mbps"], source, now)
                 for r in rows if r.get("ssid") and r.get("down_mbps")])

    def speeds_for(self, ssids: list[str], days: int = 30) -> list[float]:
        if not ssids:
            return []
        since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        with self._lock:
            rows = self._db.execute(
                f"SELECT down_mbps FROM speeds WHERE ssid IN ({','.join('?' * len(ssids))}) AND created_at >= ?",
                (*ssids, since)).fetchall()
        return [r[0] for r in rows]

    def save_place(self, rec: dict) -> int:
        """캠퍼스 와이파이 지도 기록 (modes/campus.py)"""
        from modes.campus import to_row
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT INTO places (place,created_at,ssid,bssid,quality,down_mbps,gw_ms,school_quality,aps,fingerprint,"
                "aps_info) VALUES (?,?,?,?,?,?,?,?,?,?,?)", to_row(rec))
            return int(cur.lastrowid)

    def places(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM places ORDER BY id").fetchall()
        return [{k: r[k] for k in r.keys()} | {"fingerprint": json.loads(r["fingerprint"] or "{}"),
                                               "aps_info": json.loads(r["aps_info"] or "{}")} for r in rows]

    def delete_place_record(self, rec_id: int) -> bool:
        with self._lock, self._db:
            return self._db.execute("DELETE FROM places WHERE id = ?", (rec_id,)).rowcount > 0

    def save_comparison(self, before_run: str, after_run: str, data: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO comparisons (before_run,after_run,data,created_at) VALUES (?,?,?,?)",
                (before_run, after_run, _j(data), datetime.now().isoformat(timespec="seconds")))

    def audit_for(self, run_id: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM audit WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
        return [{k: r[k] for k in r.keys()} | {"args": json.loads(r["args"] or "{}")} for r in rows]

    def save_diagnosis(self, run_id: str, source: str, *, ok: bool = True, result: dict | None = None,
                       rule_only: bool | None = None, warnings=None, errors=None, raw_text: str = "",
                       attempts: int = 0, duration_ms: int = 0, model: str = "", stats: dict | None = None) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO diagnoses (run_id,source,ok,rule_only,result,warnings,errors,raw_text,attempts,"
                "duration_ms,model,stats,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (run_id, source, int(ok), None if rule_only is None else int(rule_only), _j(result),
                 _j(warnings or []), _j(errors or []), raw_text, attempts, duration_ms, model, _j(stats or {}),
                 datetime.now().isoformat(timespec="seconds")))

    def list_runs(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT r.*, (SELECT result FROM diagnoses d WHERE d.run_id = r.run_id AND d.source = 'final' "
                "ORDER BY d.id DESC LIMIT 1) AS final FROM runs r ORDER BY r.started_at DESC, r.run_id DESC LIMIT ?",
                (limit,)).fetchall()
        out = []
        for r in rows:
            final = json.loads(r["final"]) if r["final"] else None
            out.append({"run_id": r["run_id"], "mode": r["mode"], "started_at": r["started_at"],
                        "duration_ms": r["duration_ms"], "overall": r["overall"],
                        "title": (final or {}).get("title"), "status": (final or {}).get("status"),
                        "used_ai": final is not None and final.get("ai") is not None})
        return out

    def get_run(self, run_id: str) -> dict | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if not r:
                return None
            fs = self._db.execute("SELECT * FROM findings WHERE run_id = ? ORDER BY check_id", (run_id,)).fetchall()
            ds = self._db.execute("SELECT * FROM diagnoses WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
        return {
            "run": {k: r[k] for k in r.keys()} | {"notes": json.loads(r["notes"] or "[]")},
            "findings": [{"id": f["check_id"], "status": f["status"], "summary": f["summary"],
                          "evidence": f["evidence"], "metrics": json.loads(f["metrics"] or "{}"),
                          "raw_ref": f["raw_ref"], "duration_ms": f["duration_ms"]} for f in fs],
            "diagnoses": [{"source": d["source"], "ok": bool(d["ok"]), "result": json.loads(d["result"] or "null"),
                           "warnings": json.loads(d["warnings"] or "[]"), "errors": json.loads(d["errors"] or "[]"),
                           "attempts": d["attempts"], "duration_ms": d["duration_ms"], "model": d["model"],
                           "stats": json.loads(d["stats"] or "{}"), "raw_text": d["raw_text"]} for d in ds],
        }

    def recent_llm_ms(self, n: int = 5) -> list[int]:
        with self._lock:
            rows = self._db.execute(
                "SELECT duration_ms FROM diagnoses WHERE source = 'llm' AND ok = 1 ORDER BY id DESC LIMIT ?",
                (n,)).fetchall()
        return [r[0] for r in rows]
