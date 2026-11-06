"""C07 웹 접속: 브라우저처럼 시스템 프록시를 거쳐 HTTPS 사이트가 열리는가."""
from . import config

from .models import Finding, Status, error_finding
from .util import as_list

ID, NAME = "C07", "웹 접속"

_REASON_KO = {
    "NameResolutionFailure": "주소 찾기 실패",
    "ConnectFailure": "연결 실패",
    "Timeout": "시간 초과",
    "ProxyNameResolutionFailure": "프록시 주소 찾기 실패",
    "TrustFailure": "인증서 오류",
    "SecureChannelFailure": "보안 연결 실패",
    "ReceiveFailure": "응답 받기 실패",
    "SendFailure": "요청 보내기 실패",
    "ConnectionClosed": "연결 끊김",
}


def collect(env, ctx: dict) -> dict:
    data = env.cmd("web", Urls=config.WEB_URLS, TimeoutSec=config.WEB_TIMEOUT_SEC).data
    return {"results": as_list(data.get("results")), "probe": data.get("probe")}


def probe_state(p: dict | None) -> str:
    """Windows 연결 확인 주소(msftconnecttest) 응답으로 판단: ok / captive / none(응답 없음) / unknown"""
    if not p:
        return "unknown"
    st = int(p.get("status") or 0)
    body = str(p.get("body") or "")
    loc = str(p.get("location") or "").lower()
    if st == 200 and body.startswith("Microsoft Connect Test"):
        return "ok"
    if 300 <= st < 400 and loc and "msftconnecttest" not in loc and "microsoft" not in loc:
        return "captive"
    if st == 200:
        return "captive"         # 다른 페이지로 바꿔치기 (로그인 화면)
    if st == 0:
        return "none"
    return "unknown"


def judge(raw: dict) -> Finding:
    rs = as_list(raw.get("results"))
    if not rs:
        return error_finding(ID, NAME, "웹 검사 결과 없음")
    ok = [r for r in rs if r.get("ok")]
    bad = [r for r in rs if not r.get("ok")]
    via_proxy = any(r.get("via_proxy") for r in rs)
    probe = raw.get("probe") or {}
    ps = probe_state(probe)
    skew = probe.get("skew_sec")
    clock_bad = skew is not None and abs(int(skew)) > config.CLOCK_SKEW_SEC
    tls_fail = [r for r in bad if r.get("status") in ("TrustFailure", "SecureChannelFailure")]
    m = {"success": len(ok), "total": len(rs), "via_proxy": via_proxy,
         "proxy": next((r.get("proxy") for r in rs if r.get("proxy")), ""),
         "failed": [r.get("host") for r in bad],
         "failed_direct_ok": [r.get("host") for r in bad if r.get("tcp_direct")],
         "probe": ps, "captive": ps == "captive", "portal_url": probe.get("location") or "",
         "clock_skew_sec": skew, "clock_bad": clock_bad, "tls_fail": len(tls_fail)}
    lines = []
    for r in rs:
        if r.get("ok"):
            lines.append(f"{r.get('host')}: 성공 HTTP {r.get('code')} ({r.get('ms')}ms)")
        else:
            lines.append(f"{r.get('host')}: 실패 {r.get('status')} {str(r.get('error', ''))[:80]}"
                         f" / 직접 연결(443) {'성공' if r.get('tcp_direct') else '실패'}")
    ev = "; ".join(lines) + (f". 프록시 경유: {m['proxy']}" if via_proxy else "")
    if probe:
        ev += f". 연결 확인(msftconnecttest): {ps} HTTP {probe.get('status')}"
        if skew is not None:
            ev += f", PC 시계 차이 {int(skew)}초"
    if ps == "captive":
        return Finding(ID, NAME, Status.PROBLEM, "로그인이 필요한 와이파이 (캡티브 포털)", evidence=ev, metrics=m)
    if clock_bad:
        d = abs(int(skew))
        amount = f"{d // 86400}일" if d >= 86400 else f"{d // 60}분"
        st = Status.PROBLEM if (bad or tls_fail) else Status.WARNING
        return Finding(ID, NAME, st, f"PC 시계가 {amount} {'빠름' if int(skew) > 0 else '느림'}"
                       + (", 보안 연결(HTTPS) 실패" if bad else ""), evidence=ev, metrics=m)
    if not bad:
        return Finding(ID, NAME, Status.NORMAL, f"성공 {len(ok)}/{len(rs)}" + (" (프록시 경유)" if via_proxy else ""),
                       evidence=ev, metrics=m)
    parts = [f"{r.get('host')} {_REASON_KO.get(r.get('status'), r.get('status') or '실패')}" for r in bad]
    summary = ("전부 실패: " if not ok else "일부 실패: ") + ", ".join(parts)
    if via_proxy:
        summary += ", 프록시 경유"
    if m["failed_direct_ok"]:
        summary += ", 직접 연결은 성공"
    return Finding(ID, NAME, Status.PROBLEM, summary, evidence=ev, metrics=m)
