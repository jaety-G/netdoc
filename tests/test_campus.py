"""캠퍼스 와이파이 지도: 기록 → 위치 추정 → 추천"""
import json
from datetime import datetime

from modes import campus


def scan(*aps):
    return {"ok": True, "scanned": True, "bss": [{"ssid": s, "bssid": b, "quality": q, "freq_khz": 5180000}
                                                  for b, q, s in aps]}


LIB = scan(("44:1e:98:48:aa:01", 90, "ANYANG_UNIV"), ("44:1e:98:48:aa:02", 70, "ANYANG_UNIV"), ("aa:bb:cc:00:00:01", 40, "iptime"))
LIB2 = scan(("44:1e:98:48:aa:01", 85, "ANYANG_UNIV"), ("44:1e:98:48:aa:02", 66, "ANYANG_UNIV"))
ENG = scan(("44:1e:98:48:bb:01", 60, "ANYANG_UNIV"), ("44:1e:98:48:aa:02", 25, "ANYANG_UNIV"), ("cc:00:00:00:00:09", 55, "x"))
CAFE = scan(("11:22:33:44:55:66", 80, "KT_WiFi"))


def recs():
    t = datetime(2026, 11, 16, 10, 0)
    return [campus.make_record("도서관 3층", LIB, {"ssid": "ANYANG_UNIV"}, {"down_mbps": 120.0}, t),
            campus.make_record("도서관 3층", LIB2, {"ssid": "ANYANG_UNIV"}, {"down_mbps": 100.0}, t),
            campus.make_record("공학관 2층", ENG, {"ssid": "ANYANG_UNIV"}, {"down_mbps": 12.0}, t)]


def test_fingerprint_and_similarity():
    a = campus.fingerprint(LIB)
    assert a == {"44:1e:98:48:aa:01": 90, "44:1e:98:48:aa:02": 70, "aa:bb:cc:00:00:01": 40}
    assert campus.similarity(a, a) == 1.0 and campus.similarity(a, campus.fingerprint(CAFE)) == 0.0
    assert campus.similarity(a, campus.fingerprint(LIB2)) > campus.similarity(a, campus.fingerprint(ENG))


def test_nearby_lists_current_first_then_strongest():
    scan = {"bss": [{"ssid": "A", "bssid": "AA:00:00:00:00:01", "quality": 40},
                    {"ssid": "B", "bssid": "aa:00:00:00:00:02", "quality": 90},
                    {"ssid": "B", "bssid": "aa:00:00:00:00:02", "quality": 70},
                    {"ssid": "C", "bssid": "aa:00:00:00:00:03", "quality": 60}]}
    n = campus.nearby(scan, "AA:00:00:00:00:01")
    assert [a["bssid"] for a in n] == ["aa:00:00:00:00:01", "aa:00:00:00:00:02", "aa:00:00:00:00:03"]
    assert n[0]["current"] and n[1]["quality"] == 90 and len(campus.nearby(scan, None, limit=2)) == 2


def test_connectable_keeps_saved_wifi_only():
    scan = {"profiles": ["ANYANG_UNIV"],
            "bss": [{"ssid": "ANYANG_UNIV", "bssid": "44:1e:98:48:c4:fc", "quality": 83},
                    {"ssid": "[LG_CeilingCassette A/C]888d", "bssid": "ca:dd:6a:09:88:8d", "quality": 97},
                    {"ssid": "AYU_Guest", "bssid": "44:1e:98:08:c4:fc", "quality": 90},
                    {"ssid": "ANYANG_UNIV", "bssid": "44:1e:98:24:b6:88", "quality": 90},
                    {"ssid": "", "bssid": "11:22:33:44:55:66", "quality": 99}]}
    near = campus.connectable(campus.nearby(scan, "44:1e:98:48:c4:fc", limit=0))
    assert [a["bssid"] for a in near] == ["44:1e:98:48:c4:fc", "44:1e:98:24:b6:88"]


def test_locate_finds_place_or_says_unknown():
    loc = campus.locate(LIB2, recs())
    assert loc["known"] and loc["place"] == "도서관 3층"
    assert campus.locate(ENG, recs())["place"] == "공학관 2층"
    assert not campus.locate(CAFE, recs())["known"]                     # 기록이 없는 곳


def test_rule_recommends_faster_nearby_place():
    stats = campus.place_stats(recs(), ENG)
    lib = next(s for s in stats if s["place"] == "도서관 3층")
    assert lib["n"] == 2 and lib["down_mbps"] == 110.0 and lib["school_quality"] == 88 and lib["near"] > 0
    pick = campus.rule_pick("공학관 2층", stats)
    assert pick["go"] == "도서관 3층" and pick["source"] == "rule"
    assert campus.rule_pick("도서관 3층", campus.place_stats(recs(), LIB))["go"] == "도서관 3층"   # 이미 가장 빠름


class FakeAI:
    def __init__(self, ans):
        self.ans, self.calls = ans, []
        self.model = "gemini-test"

    def chat_custom(self, system, content, schema):
        self.calls.append((schema, content))
        return {"message": {"content": json.dumps(self.ans, ensure_ascii=False)}, "model": "gemini-test"}


def test_ai_recommends_only_recorded_places():
    ai = FakeAI({"go": "도서관 3층", "why": "같은 건물은 아니지만 공유기가 겹쳐 가깝고 10배 빨라요", "tips": ["창가 자리"]})
    rep = campus.recommend(ENG, recs(), ai)
    assert rep["locate"]["place"] == "공학관 2층" and rep["pick"]["source"] == "ai" and rep["pick"]["go"] == "도서관 3층"
    schema, facts = ai.calls[0]
    assert schema["properties"]["go"]["enum"] == ["도서관 3층", "공학관 2층"]       # 기록에 있는 이름만
    assert "속도 중앙값 110.0Mbps" in facts and "위치 추정: 공학관 2층" in facts
    # 지어낸 장소는 버리고 규칙으로
    rep = campus.recommend(ENG, recs(), FakeAI({"go": "학생회관 옥상", "why": "x", "tips": []}))
    assert rep["pick"]["source"] == "rule" and rep["pick"]["go"] == "도서관 3층"


def test_store_and_server_record_then_recommend(tmp_path, monkeypatch):
    """화면 흐름: 장소 이름을 적고 '여기 기록하기' → 기록이 쌓이면 '어디로 가면 잘 터질까?'"""
    from fastapi.testclient import TestClient
    import netdoc_paths
    from server.main import create_app
    from storage import Store
    from tests.fakes import FakeLLM
    monkeypatch.setattr(netdoc_paths, "DATA", tmp_path)
    st = Store(tmp_path / "t.db")
    for r in recs():
        st.save_place(r)
    assert len(st.places()) == 3 and st.places()[0]["fingerprint"]["44:1e:98:48:aa:01"] == 90
    c = TestClient(create_app(store=st, llm=FakeLLM(running=False), runs_dir=tmp_path / "runs", warmup=False))
    H = {"X-NetDoc": "1", "host": "127.0.0.1:8765"}

    def run(body):
        jid = c.post("/api/campus", json=body, headers=H).json()["job_id"]
        out = []
        with c.stream("GET", f"/api/jobs/{jid}/events", headers=H) as r:
            et = None
            for line in r.iter_lines():
                if line.startswith("event: "):
                    et = line[7:]
                elif line.startswith("data: "):
                    out.append((et, json.loads(line[6:])["data"]))
        return out
    ev = run({"kind": "record", "place": "아리관 1층 로비", "mode": "sim", "sim": "F10"})
    rep = ev[-1][1]["report"]
    assert ev[-1][0] == "done" and rep["record"]["place"] == "아리관 1층 로비" and rep["record"]["down_mbps"]
    assert rep["total"] == 4
    ap = [d for e, d in ev if e == "campus_ap"][0]
    assert ap["bssid"] and rep["record"]["bssid"] == ap["bssid"]          # 연결된 공유기 BSSID를 기록하고 알려 줌
    assert rep["nearby"] and rep["nearby"][0]["current"] and rep["nearby"][0]["bssid"] == ap["bssid"]
    assert all(n["current"] or n["connectable"] for n in rep["nearby"])     # 연결할 수 있는 와이파이만
    ev = run({"kind": "recommend", "mode": "sim", "sim": "F10"})
    rep = ev[-1][1]["report"]
    assert rep["locate"]["place"] == "아리관 1층 로비" and rep["pick"]["source"] == "rule"
    assert c.post("/api/campus", json={"kind": "record", "place": "", "mode": "sim", "sim": "F10"}, headers=H).status_code == 400
    places = c.get("/api/campus/places", headers=H).json()
    assert {p["place"] for p in places["places"]} == {"도서관 3층", "공학관 2층", "아리관 1층 로비"}
    rid = places["records"][0]["id"]
    assert c.delete(f"/api/campus/records/{rid}", headers=H).json()["ok"]


def test_old_places_table_gets_aps_info_column(tmp_path):
    """11/16 이전 DB(주변 공유기 정보 칸 없음)도 열리고, 새 기록은 공유기 이름·채널을 남김"""
    import sqlite3
    from storage import Store
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE places (id INTEGER PRIMARY KEY AUTOINCREMENT, place TEXT, created_at TEXT, ssid TEXT, "
                "bssid TEXT, quality INTEGER, down_mbps REAL, gw_ms REAL, school_quality INTEGER, aps INTEGER, fingerprint TEXT)")
    con.execute("INSERT INTO places (place, created_at, bssid, fingerprint) VALUES ('옛 기록', '2026-11-10T10:00', 'aa:bb:cc:dd:ee:01', '{}')")
    con.commit()
    con.close()
    st = Store(db)
    assert st.places()[0]["aps_info"] == {}
    scan = {"bss": [{"ssid": "ANYANG_UNIV", "bssid": "44:1E:98:48:AA:01", "quality": 80, "freq_khz": 5180000}]}
    st.save_place(campus.make_record("도서관 3층", scan, {"ssid": "ANYANG_UNIV", "bssid": "44:1e:98:48:aa:01"}, {}))
    new = st.places()[-1]
    assert new["aps_info"]["44:1e:98:48:aa:01"] == {"ssid": "ANYANG_UNIV", "name": None, "band": "5GHz",
                                                    "channel": 36, "quality": 80}


def test_ap_groups_merge_same_place_and_bssid():
    """모은 기록 보기: 같은 장소의 같은 공유기는 한 줄, 신호는 평균, 속도는 중앙값"""
    def r(i, place, b, q, d, t):
        return {"id": i, "place": place, "bssid": b, "ssid": "ANYANG_UNIV", "quality": q, "down_mbps": d,
                "created_at": f"2026-11-16T{t}"}
    recs = [r(1, "아리관303호(랩실)", "44:1e:98:24:b6:8c", 78, None, "12:24"),
            r(2, "아리관306호", "44:1e:98:24:b6:8c", 83, 0.4, "12:59"),
            r(3, "아리관306호", "44:1e:98:48:c4:fc", 83, None, "13:01"),
            r(4, "아리관306호", "44:1e:98:48:c4:fc", 84, 1.0, "13:05"),
            r(5, "아리관306호", "44:1e:98:48:c4:fc", 83, 8.6, "13:06")]
    g = campus.ap_groups(recs)
    assert [x["place"] for x in g] == ["아리관306호", "아리관303호(랩실)"]
    aps = g[0]["aps"]
    assert [a["bssid"] for a in aps] == ["44:1e:98:48:c4:fc", "44:1e:98:24:b6:8c"]       # 빠른 공유기부터
    assert aps[0]["n"] == 3 and aps[0]["n_speed"] == 2 and aps[0]["down_mbps"] == 4.8
    assert aps[0]["quality"] == 83 and aps[0]["ids"] == [3, 4, 5]
    assert g[1]["aps"][0]["down_mbps"] is None and g[1]["aps"][0]["n"] == 1


def test_record_does_not_keep_hotspot_names():
    """주변 개인 핫스팟 이름('OO의 iPhone')은 기록에 남기지 않음 (학교·저장된 와이파이만)"""
    scan = {"bss": [{"ssid": "ANYANG_UNIV", "bssid": "44:1e:98:48:aa:01", "quality": 80, "freq_khz": 5180000},
                    {"ssid": "민수의 iPhone", "bssid": "d6:8d:26:11:22:33", "quality": 70, "freq_khz": 2462000},
                    {"ssid": "HOME_5G", "bssid": "28:4e:e9:00:00:0c", "quality": 60, "freq_khz": 5180000}],
            "profiles": ["HOME_5G"]}
    rec = campus.make_record("아리관306호", scan, {"ssid": "ANYANG_UNIV", "bssid": "44:1e:98:48:aa:01"}, {})
    assert set(rec["aps_info"]) == {"44:1e:98:48:aa:01", "28:4e:e9:00:00:0c"}
    assert "민수" not in json.dumps(rec, ensure_ascii=False)
