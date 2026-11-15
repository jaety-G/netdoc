"""안양대 모드: 안양대 사이트와 바깥 사이트를 나란히 열어 보고, 어디가 문제인지 가린다.

  바깥은 되는데 학교만 안 됨    → 학교 서버·학교 쪽 문제 (내 PC 문제 아님)
  학교 주소 찾기만 실패          → 받은 DNS가 학교 주소를 못 찾음 (공용 DNS로는 찾아지면 P19로 우회)
  학교 일부 서비스만 안 됨        → 그 서비스만 장애 (예: 포털은 되는데 학사 시스템만)
  학교는 되는데 바깥이 안 됨      → 학교 인터넷 회선·로그인 문제 (학교 안 서비스는 됨)
  둘 다 안 됨                    → 내 연결 문제 → 연결 복구(A)로

바깥 사이트는 기본 검사 C07(네이버·구글) 결과를 그대로 쓴다.
"""
from __future__ import annotations

from typing import Callable

DEFAULT = {
    "name": "안양대학교",
    "ssids": ["ANYANG_UNIV", "AYU_Guest"],
    "sites": [
        {"name": "학교 홈페이지", "url": "https://www.anyang.ac.kr/"},
        {"name": "포털", "url": "https://portal.anyang.ac.kr/"},
        {"name": "학사 시스템", "url": "https://sims.anyang.ac.kr/"},
    ],
}
PUBLIC_DNS = "1.1.1.1"


def profile() -> dict:
    return DEFAULT


def host(url: str) -> str:
    return url.split("//", 1)[-1].split("/", 1)[0].split(":", 1)[0].lower()


def on_campus(findings: dict, prof: dict | None = None) -> bool:
    prof = prof or profile()
    ssid = (findings["C02"].metrics.get("ssid") if "C02" in findings else None) or ""
    return ssid in prof["ssids"]


RunFn = Callable[..., dict]


def collect(run: RunFn, findings: dict, prof: dict | None = None) -> dict:
    """학교 사이트를 실제로 열어 보고(브라우저처럼 HTTPS), 받은 DNS와 공용 DNS로 학교 주소를 찾아 본다"""
    prof = prof or profile()
    urls = [s["url"] for s in prof["sites"]]
    web = run("web", Urls=urls, TimeoutSec=6) or {}
    servers = list((findings["C06"].metrics.get("servers") if "C06" in findings else None) or [])[:1]
    names = list(dict.fromkeys(host(u) for u in urls))
    dns = run("dns", Servers=list(dict.fromkeys(servers + [PUBLIC_DNS]))[:2], Names=names) or {}
    return {"profile": prof, "web": web.get("results") or [], "dns": dns.get("results") or [], "servers": servers}


def _kind(r: dict) -> str:
    """사이트 하나의 결과: ok / dns / connect / timeout / http / cert / other"""
    if r.get("ok"):
        return "http" if int(r.get("code") or 0) >= 500 else "ok"
    st = str(r.get("status") or "")
    if st == "NameResolutionFailure":
        return "dns"
    if st == "Timeout":
        return "timeout"
    if st in ("ConnectFailure", "ConnectionClosed", "ReceiveFailure", "SendFailure"):
        return "connect"
    if st in ("TrustFailure", "SecureChannelFailure"):
        return "cert"
    return "other"


KIND_KO = {"ok": "열림", "dns": "주소 찾기 실패", "connect": "연결 실패", "timeout": "응답 없음(시간 초과)",
           "http": "서버 오류", "cert": "보안 인증서 오류", "other": "열리지 않음"}


def judge(raw: dict, findings: dict) -> dict:
    """반환: {kind, title, cause, advice, rx, rows, school_ok, outside_ok, mine}
    rx: 넷닥이 해 볼 처방 (예: 학교 주소만 받은 DNS로 못 찾으면 P19 공용 DNS)"""
    prof = raw.get("profile") or DEFAULT
    by_url = {r.get("url"): r for r in raw.get("web") or []}
    rows = []
    for s in prof["sites"]:
        r = by_url.get(s["url"]) or {"ok": False, "status": "Other"}
        k = _kind(r)
        rows.append({"name": s["name"], "url": s["url"], "host": host(s["url"]), "kind": k, "kind_ko": KIND_KO[k],
                     "ms": r.get("ms"), "code": r.get("code")})
    c07 = findings.get("C07")
    outside = [r for r in ((c07.metrics.get("results") if c07 else None) or [])]
    if not outside and c07 is not None:
        outside = []
    out_ok = c07 is not None and c07.status.value == "normal"
    out_rows = [{"name": r.get("host") or r.get("url"), "kind": _kind(r), "kind_ko": KIND_KO[_kind(r)], "ms": r.get("ms")}
                for r in outside]
    ok = [r for r in rows if r["kind"] == "ok"]
    bad = [r for r in rows if r["kind"] != "ok"]

    # 받은 DNS와 공용 DNS로 학교 주소 찾기 비교
    servers = raw.get("servers") or []
    dres = raw.get("dns") or []
    def resolved(sv, name):
        return any(x.get("ok") for x in dres if x.get("server") == sv and x.get("name") == name)
    dns_bad = [r for r in bad if r["kind"] == "dns"]
    public_finds = bool(dns_bad) and all(resolved(PUBLIC_DNS, r["host"]) for r in dns_bad)
    mine_finds = bool(dns_bad) and servers and all(resolved(servers[0], r["host"]) for r in dns_bad)

    name = prof["name"]
    base = {"rows": rows, "outside": out_rows, "school": name, "school_ok": len(ok), "school_n": len(rows),
            "outside_ok": out_ok, "rx": []}
    names_bad = ", ".join(r["name"] for r in bad)
    if not bad and out_ok:
        slow = [r for r in rows if (r.get("ms") or 0) > 3000]
        return base | {"kind": "all_ok", "title": f"{name} 사이트와 바깥 사이트 모두 열려요",
                       "cause": "학교 사이트도, 바깥 사이트도 정상이에요."
                                + (f" 다만 {', '.join(r['name'] for r in slow)}는 3초 넘게 걸렸어요 (학교 서버가 바쁜 시간일 수 있어요)."
                                   if slow else ""),
                       "advice": "특정 메뉴만 안 되면 그 서비스 쪽 문제일 가능성이 커요. 브라우저를 바꾸거나 시크릿 창에서 다시 해 보세요."}
    if bad and not ok and not out_ok:
        return base | {"kind": "mine", "title": "학교 사이트도 바깥 사이트도 안 열려요",
                       "cause": "학교만의 문제가 아니라 이 PC의 인터넷 연결이 끊긴 상태예요.",
                       "advice": "연결 복구를 먼저 할게요.", "mine": True}
    if ok and not out_ok:
        return base | {"kind": "outside_down", "title": f"{name} 사이트는 되는데 바깥 인터넷이 안 돼요",
                       "cause": "학교 안 서비스까지는 닿지만 학교 밖으로 나가는 길이 막혀 있어요. 학교 인터넷 회선 장애이거나 "
                                "와이파이 로그인(인증)이 끝나지 않았을 수 있어요.",
                       "advice": "와이파이 로그인 화면이 뜨는지 확인하고, 계속되면 학교 전산실에 '교내망은 되는데 외부 인터넷이 안 됨'으로 알려 주세요."}
    # 여기부터: 바깥은 되고 학교 사이트 일부·전부가 안 됨
    if dns_bad and len(dns_bad) == len(bad) and public_finds and not mine_finds:
        return base | {"kind": "school_dns", "title": f"{name} 주소만 찾지 못해요 (DNS)",
                       "cause": f"지금 쓰는 DNS 서버({', '.join(servers) or '자동'})가 {names_bad}의 주소를 찾지 못하지만, "
                                f"공용 DNS({PUBLIC_DNS})로는 찾아져요.",
                       "advice": "공용 DNS로 잠시 바꿔 볼게요. 백업해 두었다가 언제든 원래대로 돌릴 수 있어요.", "rx": ["P19"]}
    if dns_bad and len(dns_bad) == len(bad):
        return base | {"kind": "school_dns_down", "title": f"{name} 주소가 어디서도 찾아지지 않아요",
                       "cause": f"{names_bad}의 주소를 받은 DNS로도 공용 DNS로도 찾지 못해요. 학교 쪽 주소 설정(DNS)에 문제가 있어요.",
                       "advice": "이 PC에서 고칠 수 없어요. 잠시 뒤 다시 시도하고, 계속되면 학교 전산실에 알려 주세요."}
    if ok:
        return base | {"kind": "school_partial", "title": f"{names_bad}만 안 열려요",
                       "cause": f"같은 학교의 {', '.join(r['name'] for r in ok)}는 열리고 바깥 사이트도 정상이에요. "
                                f"{names_bad} 서비스만 장애예요 ({', '.join(r['kind_ko'] for r in bad)}).",
                       "advice": "이 PC 문제가 아니라 그 서비스 서버 쪽 문제예요. 학교 공지를 확인하거나 잠시 뒤 다시 시도해 주세요."}
    kinds = ", ".join(sorted({r["kind_ko"] for r in bad}))
    return base | {"kind": "school_down", "title": f"{name} 사이트만 안 열려요",
                   "cause": f"바깥 사이트(네이버·구글)는 정상인데 학교 사이트가 모두 안 열려요 ({kinds}). "
                            "학교 서버나 학교 쪽 회선 문제예요. 이 PC 문제가 아니에요.",
                   "advice": "휴대폰 데이터로도 안 열리면 학교 서버 장애가 확실해요. 잠시 뒤 다시 시도하거나 학교 공지를 확인해 주세요."}


def text(v: dict) -> str:
    """AI·기록용 한 줄 요약"""
    rows = "; ".join(f"{r['name']}({r['host']}): {r['kind_ko']}" + (f" {r['ms']}ms" if r.get("ms") and r["kind"] == "ok" else "")
                     for r in v["rows"])
    return f"{rows}. 바깥 사이트 {'정상' if v['outside_ok'] else '안 됨'} → {v['title']}"


def run_school(findings: list, *, get_runner: Callable[[], RunFn], backend, emit: Callable[[str, dict], None]) -> dict:
    """안양대 모드 본체. 반환: {before, after, fix, verdict}
    get_runner: 지금 상태로 검사 명령을 부르는 함수를 돌려줌 (시뮬레이션은 처방 뒤 상태가 바뀜)
    학교 주소만 받은 DNS로 못 찾으면 공용 DNS(P19)를 해 보고, 학교 사이트로 다시 확인해 나아졌을 때만 남긴다.
    (처방 엔진의 확인은 C06·C07(네이버·구글)을 보는데, 여기선 그 둘이 처음부터 정상이라 학교 사이트로 따로 확인)"""
    from prescriptions import engine
    fs = {f.id: f for f in findings}
    emit("school_start", {"school": DEFAULT["name"], "sites": [s["name"] for s in DEFAULT["sites"]]})
    before = judge(collect(get_runner(), fs), fs)
    emit("school_compare", before)
    rep = {"mode": "S", "before": before, "after": before, "fix": None, "summary": before["title"]}
    if "P19" not in before.get("rx", []):
        return rep
    ctx = getattr(backend, "ctx", {}) or {}
    args = engine.apply_args("P19", ctx, fs)
    emit("school_fix", {"rx": "P19", "name": "공용 DNS로 임시 변경", "phase": "apply"})
    b = backend.call("P19", "backup", args, "rule")
    if not b.get("ok"):
        rep["fix"] = {"rx": "P19", "result": "failed", "message": f"백업 실패: {b.get('error')}"}
        emit("school_fix", rep["fix"] | {"phase": "done"})
        return rep
    bk = b.get("data") or {}
    r = backend.call("P19", "apply", args, "rule")
    after = judge(collect(get_runner(), fs), fs) if r.get("ok") else before
    if r.get("ok") and after["school_ok"] > before["school_ok"]:
        rep["fix"] = {"rx": "P19", "result": "kept",
                      "message": f"학교 사이트 {before['school_ok']}/{before['school_n']} → {after['school_ok']}/{after['school_n']} 열림"}
        rep["summary"] = f"고쳤어요: {before['title']}"
    else:
        backend.call("P19", "restore", engine.restore_args("P19", ctx, bk), "rule")
        rep["fix"] = {"rx": "P19", "result": "reverted",
                      "message": "공용 DNS로 바꿔도 학교 사이트가 열리지 않아 원래대로 돌림" if r.get("ok")
                      else f"적용 실패: {r.get('error')}"}
        after = before
    rep["after"] = after
    emit("school_fix", rep["fix"] | {"phase": "done"})
    return rep
