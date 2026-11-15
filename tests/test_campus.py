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
    ev = run({"kind": "recommend", "mode": "sim", "sim": "F10"})
    rep = ev[-1][1]["report"]
    assert rep["locate"]["place"] == "아리관 1층 로비" and rep["pick"]["source"] == "rule"
    assert c.post("/api/campus", json={"kind": "record", "place": "", "mode": "sim", "sim": "F10"}, headers=H).status_code == 400
    places = c.get("/api/campus/places", headers=H).json()
    assert {p["place"] for p in places["places"]} == {"도서관 3층", "공학관 2층", "아리관 1층 로비"}
    rid = places["records"][0]["id"]
    assert c.delete(f"/api/campus/records/{rid}", headers=H).json()["ok"]
