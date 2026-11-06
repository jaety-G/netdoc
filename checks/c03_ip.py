"""C03 IP: IP 주소를 자동으로 정상 받았는가."""
import re

from .models import Finding, Status, error_finding
from .util import clean_list

ID, NAME = "C03", "IP"


def collect(env, ctx: dict) -> dict:
    return {"ip": ctx.get("ip"), "adapter": ctx.get("adapter"), "services": ctx.get("services", []),
            "ctx_error": ctx.get("ctx_error", "")}


def _split(v) -> list[str]:
    return [x for x in re.split(r"[,\s]+", str(v or "")) if x]


def dns_source(ip: dict | None) -> str:
    """수동 DNS가 어디에 들어 있는지: adapter(어댑터 속성) / network(Windows 11 설정의 와이파이별 DNS) /
    unknown(저장 위치는 못 찾았지만 공유기가 준 DNS와 전혀 다름) / "" (자동)."""
    ip = ip or {}
    if str(ip.get("dns_static") or "").strip():
        return "adapter"
    if str(ip.get("dns_profile") or "").strip():
        return "network"
    now, dhcp = set(_split(" ".join(map(str, clean_list(ip.get("dns_servers")))))), set(_split(ip.get("dns_dhcp")))
    if now and dhcp and not (now & dhcp) and str(ip.get("dhcp", "")).lower() in ("enabled", "true"):
        return "unknown"
    return ""


def dns_mode(ip: dict | None) -> str:
    return "manual" if dns_source(ip) else "auto"


def judge(raw: dict) -> Finding:
    if raw.get("ctx_error"):
        return error_finding(ID, NAME, raw["ctx_error"])
    ip = raw.get("ip")
    adapter = raw.get("adapter") or {}
    svc = {str(x.get("name", "")).lower(): x for x in clean_list(raw.get("services")) if isinstance(x, dict)}
    dhcp_svc = svc.get("dhcp")
    dhcp_stopped = bool(dhcp_svc) and str(dhcp_svc.get("status")).lower() != "running"
    if adapter.get("ipv4_binding") is False:
        return Finding(ID, NAME, Status.PROBLEM, "IP 없음, IPv4 사용 꺼짐 (어댑터 속성에서 체크 해제)",
                       evidence="Wi-Fi 속성의 '인터넷 프로토콜 버전 4(TCP/IPv4)'가 꺼져 있음",
                       metrics={"address": None, "ipv4_off": True, "dhcp_service_stopped": dhcp_stopped})
    if not raw.get("adapter") or not ip:
        return Finding(ID, NAME, Status.PROBLEM, "IP 없음 (어댑터 사용 불가)", metrics={"address": None})

    addrs = [a for a in clean_list(ip.get("addresses")) if isinstance(a, dict) and a.get("address")]
    real = [a for a in addrs if not str(a["address"]).startswith("169.254.")]
    apipa = [a for a in addrs if str(a["address"]).startswith("169.254.")]
    manual = str(ip.get("dhcp", "")).lower() == "disabled"
    mode_ko = "수동" if manual else "자동"
    gws = [g for g in clean_list(ip.get("gateways")) if g != "0.0.0.0"]
    dns = [str(d) for d in clean_list(ip.get("dns_servers"))]
    m = {
        "address": (real or apipa or [{}])[0].get("address"),
        "prefix": (real or apipa or [{}])[0].get("prefix"),
        "dhcp": not manual,
        "gateway": gws[0] if gws else None,
        "dns_servers": dns,
        "dns_mode": dns_mode(ip),
        "dhcp_server": ip.get("dhcp_server") or None,
        "dhcp_service_stopped": dhcp_stopped,
        "mtu": ip.get("mtu"),
        "duplicate": any(str(a.get("state")).lower() == "duplicate" for a in addrs),
    }
    ev = (f"주소 {', '.join(a['address'] + '/' + str(a.get('prefix')) for a in addrs) or '없음'}, "
          f"게이트웨이 {', '.join(gws) or '없음'}, DNS {', '.join(dns) or '없음'} "
          f"({'수동' if m['dns_mode'] == 'manual' else '자동'}), DHCP {ip.get('dhcp')}")

    svc_note = ", DHCP 클라이언트 서비스 꺼짐" if (dhcp_stopped and not manual) else ""
    if m["duplicate"]:
        return Finding(ID, NAME, Status.PROBLEM, f"IP 충돌, {addrs[0]['address']} ({mode_ko})", evidence=ev + ". 같은 주소를 쓰는 기기가 있음",
                       metrics=m)
    if not real and apipa:
        return Finding(ID, NAME, Status.PROBLEM, f"{apipa[0]['address']} ({mode_ko}){svc_note}", evidence=ev, metrics=m)
    if not real:
        return Finding(ID, NAME, Status.PROBLEM, f"IP 없음 ({mode_ko}){svc_note}", evidence=ev, metrics=m)
    a = real[0]["address"]
    if svc_note:
        return Finding(ID, NAME, Status.WARNING, f"자동, {a}{svc_note} (주소를 다시 받지 못함)", evidence=ev, metrics=m)
    if manual:
        return Finding(ID, NAME, Status.WARNING, f"수동 설정, {a}, 게이트웨이 {m['gateway'] or '없음'}",
                       evidence=ev, metrics=m)
    if not gws:
        return Finding(ID, NAME, Status.WARNING, f"자동, {a}, 게이트웨이 없음", evidence=ev, metrics=m)
    mtu = ip.get("mtu")
    if mtu and int(mtu) != 1500:
        m["mtu_nondefault"] = True
        return Finding(ID, NAME, Status.WARNING, f"자동, {a}, MTU {mtu} (기본 1500과 다름)", evidence=ev + f", MTU {mtu}",
                       metrics=m)
    return Finding(ID, NAME, Status.NORMAL, f"자동, {a}, 게이트웨이 {m['gateway']}", evidence=ev, metrics=m)
