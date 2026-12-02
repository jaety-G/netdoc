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
        self._db.execute("PRAGMA busy_timeout = 5000")
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
            self._db.execute("PRAGMA synchronous = NORMAL")
        self._db.executescript(SCHEMA)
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
        """개발 도구의 'AI 사용 집계': Gemini·로컬 각각 횟수, 성공, 평균 시간, 로컬로 넘긴 이유, 최근 호출 (SQL 집계)"""
        with self._lock:
            total = int(self._db.execute("SELECT COUNT(*) FROM ai_calls").fetchone()[0])
            src_rows = self._db.execute(
                "SELECT source, COUNT(*) AS calls, SUM(CASE WHEN ok=1 THEN 1 ELSE 0 END) AS ok_cnt, "
                "AVG(CASE WHEN ok=1 THEN ms END) AS avg_ms FROM ai_calls GROUP BY source"
            ).fetchall()
            model_rows = self._db.execute(
                "SELECT DISTINCT source, model FROM ai_calls WHERE model != '' ORDER BY model"
            ).fetchall()
            fb_rows = self._db.execute(
                "SELECT fallback, COUNT(*) AS cnt FROM ai_calls "
                "WHERE source='local' AND fallback != '' GROUP BY fallback"
            ).fetchall()
            purp_rows = self._db.execute(
                "SELECT purpose, source, COUNT(*) AS cnt FROM ai_calls "
                "WHERE ok=1 AND source IN ('gemini','local') GROUP BY purpose, source"
            ).fetchall()
            purp_all = self._db.execute("SELECT DISTINCT purpose FROM ai_calls").fetchall()
            recent_rows = [dict(r) for r in self._db.execute(
                "SELECT * FROM ai_calls ORDER BY id DESC LIMIT ?", (max(0, int(recent)),)
            ).fetchall()]
        models_by_src: dict[str, list[str]] = {}
        for r in model_rows:
            models_by_src.setdefault(r["source"], []).append(r["model"])
        src_map = {r["source"]: r for r in src_rows}
        out = {"total": total, "by_source": {}, "fallbacks": {r["fallback"]: int(r["cnt"]) for r in fb_rows},
               "by_purpose": {r["purpose"] or "": {"gemini": 0, "local": 0} for r in purp_all},
               "recent": recent_rows}
        for src in ("gemini", "local"):
            r = src_map.get(src)
            ok = int(r["ok_cnt"] or 0) if r else 0
            out["by_source"][src] = {
                "calls": int(r["calls"]) if r else 0,
                "ok": ok,
                "avg_ms": int(r["avg_ms"]) if r and ok and r["avg_ms"] is not None else None,
                "models": models_by_src.get(src, []),
            }
        for r in purp_rows:
            p = out["by_purpose"].setdefault(r["purpose"] or "", {"gemini": 0, "local": 0})
            p[r["source"]] = int(r["cnt"])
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

    def save_comparison(self, before_run: str, after_run: str, data: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO comparisons (before_run,after_run,data,created_at) VALUES (?,?,?,?)",
                (before_run, after_run, _j(data), datetime.now().isoformat(timespec="seconds")))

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
