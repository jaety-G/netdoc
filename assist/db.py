"""비서 기록 (SQLite, storage/db.py의 같은 파일·같은 잠금). 노트북 밖으로 나가지 않는다.

rooms       강의실 (버튼, + 로 추가)
bandit_obs  공유기 학습 점수 (강의실, 공유기, 기준, 0~1점, 시간대)
samples     연결 품질 측정 (몇 초~몇 분마다)
net_events  연결·옮김·끊김·고정 풀기 같은 사건 ("아까 왜 끊겼어?"의 근거)
tasks       작업 계획과 진행 기록
chat        대화
timetable   시간표

개인정보: 연결할 수 있는 와이파이(이 PC에 저장된 이름)만 기록한다. 주변 개인 핫스팟 이름은 남기지 않는다.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

SCHEMA = """
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, created_at TEXT, last_used TEXT
);
CREATE TABLE IF NOT EXISTS bandit_obs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, room_id INTEGER, bssid TEXT, ssid TEXT, goal TEXT, reward REAL,
    weight REAL, period TEXT, created_at TEXT, source TEXT, down_mbps REAL
);
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, room_id INTEGER, bssid TEXT, ssid TEXT, connected INTEGER,
    rtt_ms REAL, jitter_ms REAL, loss REAL, down_mbps REAL, quality INTEGER, task_id TEXT
);
CREATE TABLE IF NOT EXISTS net_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, kind TEXT, room_id INTEGER, bssid TEXT, detail TEXT,
    task_id TEXT
);
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY, created_at TEXT, updated_at TEXT, status TEXT, plan TEXT, summary TEXT, log TEXT
);
CREATE TABLE IF NOT EXISTS chat (
    id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, role TEXT, text TEXT, data TEXT
);
CREATE TABLE IF NOT EXISTS timetable (
    id INTEGER PRIMARY KEY AUTOINCREMENT, day INTEGER, start TEXT, end TEXT, subject TEXT, room TEXT
);
CREATE TABLE IF NOT EXISTS ap_names (
    bssid TEXT PRIMARY KEY, n INTEGER UNIQUE, created_at TEXT
);
CREATE TABLE IF NOT EXISTS ap_room_names (
    room_id INTEGER, bssid TEXT, n INTEGER, created_at TEXT, PRIMARY KEY (room_id, bssid)
);
CREATE INDEX IF NOT EXISTS idx_obs_room ON bandit_obs(room_id, goal);
CREATE INDEX IF NOT EXISTS idx_samples_t ON samples(created_at);
CREATE INDEX IF NOT EXISTS idx_events_t ON net_events(created_at);
"""

KEEP_DAYS = 120            # 이보다 오래된 측정·사건·학습 점수는 지움 (한 학기쯤, 공유기 배치가 바뀌었을 수 있음)


def _iso(t: datetime) -> str:
    return t.isoformat(timespec="seconds")


def _j(x) -> str:
    return json.dumps(x, ensure_ascii=False)


class AssistStore:
    def __init__(self, store):
        self._db = store._db
        self._lock = store._lock
        with self._lock, self._db:
            self._db.executescript(SCHEMA)
            # 11/25 이전 DB: 속도 칸 추가 (빈칸으로, 기존 점수는 그대로. 옛 코드는 이 칸을 읽지 않아 같이 써도 됨)
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(bandit_obs)")}
            if "down_mbps" not in cols:
                self._db.execute("ALTER TABLE bandit_obs ADD COLUMN down_mbps REAL")
            # 공유기 번호 표가 새로 생긴 DB: 지금까지 배운 순서로 번호를 매겨 두어 이름이 바뀌지 않게
            if not self._db.execute("SELECT 1 FROM ap_names LIMIT 1").fetchone():
                for i, (b,) in enumerate(self._db.execute(
                        "SELECT bssid FROM bandit_obs GROUP BY bssid ORDER BY MIN(id)").fetchall(), 1):
                    self._db.execute("INSERT OR IGNORE INTO ap_names (bssid, n, created_at) VALUES (?, ?, '')", (b, i))

    def _all(self, sql: str, args=()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    def _run(self, sql: str, args=()) -> int:
        with self._lock, self._db:
            cur = self._db.execute(sql, args)
            return int(cur.lastrowid or cur.rowcount or 0)

    def prune(self, now: datetime) -> None:
        old = _iso(now - timedelta(days=KEEP_DAYS))
        with self._lock, self._db:
            for t in ("samples", "net_events", "bandit_obs"):
                self._db.execute(f"DELETE FROM {t} WHERE created_at < ?", (old,))
            self._db.execute("DELETE FROM chat WHERE id NOT IN (SELECT id FROM chat ORDER BY id DESC LIMIT 400)")

    # ---------------------------------------------------------------- 강의실
    def rooms(self) -> list[dict]:
        rows = self._all("SELECT r.*, (SELECT COUNT(*) FROM bandit_obs o WHERE o.room_id = r.id) AS obs "
                         "FROM rooms r ORDER BY COALESCE(r.last_used, r.created_at) DESC, r.id")
        return rows

    def room(self, room_id: int) -> dict | None:
        r = self._all("SELECT * FROM rooms WHERE id = ?", (room_id,))
        return r[0] if r else None

    def room_by_name(self, name: str) -> dict | None:
        r = self._all("SELECT * FROM rooms WHERE name = ?", (name.strip(),))
        return r[0] if r else None

    def add_room(self, name: str, now: datetime) -> dict:
        name = name.strip()[:30]
        if not name:
            raise ValueError("강의실 이름이 비었어요")
        got = self.room_by_name(name)
        if got:
            return got
        self._run("INSERT INTO rooms (name, created_at) VALUES (?, ?)", (name, _iso(now)))
        return self.room_by_name(name)

    def rename_room(self, room_id: int, name: str) -> dict:
        name = name.strip()[:30]
        if not name:
            raise ValueError("강의실 이름이 비었어요")
        other = self.room_by_name(name)
        if other and other["id"] != room_id:
            raise ValueError("같은 이름의 강의실이 이미 있어요")
        self._run("UPDATE rooms SET name = ? WHERE id = ?", (name, room_id))
        return self.room(room_id)

    def delete_room(self, room_id: int) -> bool:
        with self._lock, self._db:
            n = self._db.execute("DELETE FROM rooms WHERE id = ?", (room_id,)).rowcount
            self._db.execute("DELETE FROM bandit_obs WHERE room_id = ?", (room_id,))
        return n > 0

    def touch_room(self, room_id: int, now: datetime) -> None:
        self._run("UPDATE rooms SET last_used = ? WHERE id = ?", (_iso(now), room_id))

    # ---------------------------------------------------------------- 학습 점수
    def add_obs(self, room_id: int, bssid: str, ssid: str, goal: str, reward: float, period: str, now: datetime,
                weight: float = 1.0, source: str = "", down: float | None = None) -> None:
        self._run("INSERT INTO bandit_obs (room_id,bssid,ssid,goal,reward,weight,period,created_at,source,down_mbps) "
                  "VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (room_id, str(bssid).lower(), ssid, goal, float(reward), float(weight), period, _iso(now), source,
                   None if down is None else float(down)))

    def obs(self, room_id: int) -> list[dict]:
        return self._all("SELECT * FROM bandit_obs WHERE room_id = ? ORDER BY id", (room_id,))

    def ap_number(self, bssid: str) -> int:
        """공유기 번호 ('3번 공유기'). 처음 본 순간 정해서 저장 → 넷닥을 다시 켜도 같은 번호 (11/25)"""
        b = str(bssid).lower()
        with self._lock, self._db:
            row = self._db.execute("SELECT n FROM ap_names WHERE bssid = ?", (b,)).fetchone()
            if row:
                return int(row[0])
            n = int(self._db.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM ap_names").fetchone()[0])
            self._db.execute("INSERT INTO ap_names (bssid, n, created_at) VALUES (?, ?, ?)",
                             (b, n, _iso(datetime.now())))
            return n

    def ap_room_number(self, room_id: int, bssid: str) -> int:
        """강의실 안 공유기 번호 ('아리관306호 1번 공유기', 11/30). 강의실마다 1번부터.
        처음 물을 때 그 강의실에서 배운 순서로 번호를 매겨 두고, 그 뒤 처음 보는 공유기는 다음 번호. 한 번 정하면 그대로"""
        b = str(bssid).lower()
        with self._lock, self._db:
            if not self._db.execute("SELECT 1 FROM ap_room_names WHERE room_id = ? LIMIT 1", (room_id,)).fetchone():
                learned = self._db.execute("SELECT bssid FROM bandit_obs WHERE room_id = ? GROUP BY bssid ORDER BY MIN(id)",
                                           (room_id,)).fetchall()
                for i, (x,) in enumerate(learned, 1):
                    self._db.execute("INSERT OR IGNORE INTO ap_room_names (room_id, bssid, n, created_at) VALUES (?, ?, ?, '')",
                                     (room_id, x, i))
            row = self._db.execute("SELECT n FROM ap_room_names WHERE room_id = ? AND bssid = ?", (room_id, b)).fetchone()
            if row:
                return int(row[0])
            n = int(self._db.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM ap_room_names WHERE room_id = ?",
                                     (room_id,)).fetchone()[0])
            self._db.execute("INSERT INTO ap_room_names (room_id, bssid, n, created_at) VALUES (?, ?, ?, ?)",
                             (room_id, b, n, _iso(datetime.now())))
            return n

    def has_source(self, source: str) -> bool:
        return bool(self._all("SELECT 1 FROM bandit_obs WHERE source = ? LIMIT 1", (source,)))

    def room_bssids(self, room_id: int) -> set[str]:
        return {r["bssid"] for r in self._all("SELECT DISTINCT bssid FROM bandit_obs WHERE room_id = ?", (room_id,))}

    # ---------------------------------------------------------------- 측정·사건
    def add_sample(self, now: datetime, room_id, ap: dict | None, q: dict, down: float | None = None,
                   task_id: str | None = None) -> None:
        ap = ap or {}
        self._run("INSERT INTO samples (created_at,room_id,bssid,ssid,connected,rtt_ms,jitter_ms,loss,down_mbps,quality,"
                  "task_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (_iso(now), room_id, str(ap.get("bssid") or "").lower(), ap.get("ssid"), int(bool(q.get("connected"))),
                   q.get("rtt_ms"), q.get("jitter_ms"), q.get("loss"), down, ap.get("quality"), task_id))

    def samples(self, since: datetime, room_id: int | None = None) -> list[dict]:
        if room_id is None:
            return self._all("SELECT * FROM samples WHERE created_at >= ? ORDER BY id", (_iso(since),))
        return self._all("SELECT * FROM samples WHERE created_at >= ? AND room_id = ? ORDER BY id",
                         (_iso(since), room_id))

    def add_event(self, now: datetime, kind: str, room_id=None, bssid: str | None = None, detail: dict | None = None,
                  task_id: str | None = None) -> None:
        self._run("INSERT INTO net_events (created_at,kind,room_id,bssid,detail,task_id) VALUES (?,?,?,?,?,?)",
                  (_iso(now), kind, room_id, str(bssid or "").lower(), _j(detail or {}), task_id))

    def events(self, since: datetime) -> list[dict]:
        rows = self._all("SELECT * FROM net_events WHERE created_at >= ? ORDER BY id", (_iso(since),))
        for r in rows:
            r["detail"] = json.loads(r["detail"] or "{}")
        return rows

    # ---------------------------------------------------------------- 작업
    def save_task(self, t: dict, now: datetime) -> None:
        self._run("INSERT OR REPLACE INTO tasks (id,created_at,updated_at,status,plan,summary,log) VALUES (?,?,?,?,?,?,?)",
                  (t["id"], t.get("created_at") or _iso(now), _iso(now), t["status"], _j(t["plan"]),
                   t.get("summary") or "", _j(t.get("log") or [])))

    def tasks(self, statuses: tuple[str, ...] | None = None, limit: int = 30) -> list[dict]:
        if statuses:
            q = f"SELECT * FROM tasks WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY created_at DESC LIMIT ?"
            rows = self._all(q, (*statuses, limit))
        else:
            rows = self._all("SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,))
        for r in rows:
            r["plan"] = json.loads(r["plan"] or "{}")
            r["log"] = json.loads(r["log"] or "[]")
        return rows

    # ---------------------------------------------------------------- 대화
    def add_chat(self, role: str, text: str, now: datetime, data: dict | None = None) -> int:
        return self._run("INSERT INTO chat (created_at,role,text,data) VALUES (?,?,?,?)",
                         (_iso(now), role, text, _j(data or {})))

    def chat(self, after: int = 0, limit: int = 100) -> list[dict]:
        rows = self._all("SELECT * FROM chat WHERE id > ? ORDER BY id DESC LIMIT ?", (after, limit))[::-1]
        for r in rows:
            r["data"] = json.loads(r["data"] or "{}")
        return rows

    def clear_chat(self) -> None:
        self._run("DELETE FROM chat")

    # ---------------------------------------------------------------- 시간표
    def timetable(self) -> list[dict]:
        return self._all("SELECT * FROM timetable ORDER BY day, start")

    def set_timetable(self, rows: list[dict]) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM timetable")
            self._db.executemany("INSERT INTO timetable (day,start,end,subject,room) VALUES (?,?,?,?,?)",
                                 [(int(r["day"]), r["start"], r["end"], r.get("subject") or "", r.get("room") or "")
                                  for r in rows])
