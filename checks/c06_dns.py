"""C06 DNS: 설정된 DNS 서버가 이름을 찾아주는가 (캐시·hosts를 거치지 않고 서버에 직접 질의)."""
from . import config
from .c03_ip import dns_mode, dns_source
from .models import Finding, Status
from .util import as_list, clean_list

ID, NAME = "C06", "DNS"


def collect(env, ctx: dict) -> dict:
    ip = ctx.get("ip") or {}
    servers = [str(s) for s in clean_list(ip.get("dns_servers"))][: config.DNS_MAX_SERVERS]
    svc = {str(x.get("name", "")).lower(): x for x in as_list(ctx.get("services")) if isinstance(x, dict)}
    dc = svc.get("dnscache")
    raw = {"servers": servers, "mode": dns_mode(ip), "source": dns_source(ip), "names": list(config.DNS_NAMES), "results": [], "control": None,
           "dnscache_stopped": bool(dc) and str(dc.get("status")).lower() != "running"}
    if servers:
        ctl = config.DNS_CONTROL if config.DNS_CONTROL not in servers else config.DNS_CONTROL_ALT
        data = env.cmd("dns", Servers=servers, Names=config.DNS_NAMES, Control=ctl).data
        raw["results"] = as_list(data.get("results"))
        raw["control"] = data.get("control")
    return raw


def judge(raw: dict) -> Finding:
    servers = raw.get("servers") or []
    mode_ko = {"network": "수동, 이 와이파이 전용 설정", "adapter": "수동", "unknown": "수동으로 보임"}.get(
        raw.get("source") or "", "수동" if raw.get("mode") == "manual" else "자동")
    if not servers:
        return Finding(ID, NAME, Status.PROBLEM, "DNS 서버 없음", evidence="어댑터에 DNS 서버 주소가 없음",
                       metrics={"success": 0, "total": len(raw.get("names") or []), "avg_ms": None, "mode": raw.get("mode")})
    names = raw.get("names") or []
    results = as_list(raw.get("results"))
    best: dict[str, int | None] = {}
    for n in names:
        # 서버가 오류 없이 답했으면 성공 (A 레코드가 없는 이름도 'DNS가 동작한다'는 증거)
        oks = [r["ms"] for r in results if r.get("name") == n and (r.get("ok") or not r.get("error"))]
        best[n] = min(oks) if oks else None
    success = sum(1 for v in best.values() if v is not None)
    total = len(names)
    times = [v for v in best.values() if v is not None]
    avg = round(sum(times) / len(times)) if times else None
    primary_ok = any(r.get("ok") or not r.get("error") for r in results if r.get("server") == servers[0])
    server_txt = f"DNS 서버 {', '.join(servers)} ({mode_ko})"
    failed = [n for n, v in best.items() if v is None]
    errs = sorted({str(r.get("error", ""))[:80] for r in results if not r.get("ok") and r.get("error")})
    ctl = raw.get("control") or {}
    control_ok = (ctl.get("ok") or not ctl.get("error")) if ctl else None
    m = {"success": success, "total": total, "avg_ms": avg, "servers": servers, "mode": raw.get("mode"), "source": raw.get("source"),
         "primary_ok": primary_ok, "failed": failed, "control_server": ctl.get("server"), "control_ok": control_ok,
         "dnscache_stopped": bool(raw.get("dnscache_stopped"))}
    ev = (f"{', '.join(names)} 조회: 성공 {success}/{total}" + (f", 평균 {avg}ms" if avg is not None else "")
          + f". {server_txt}" + (f". 오류: {' / '.join(errs)}" if errs else ""))

    if success == 0:
        ev = f"{', '.join(names)} 조회 모두 실패. {server_txt}" + (f". 오류: {' / '.join(errs)}" if errs else "")
        tail = ""
        if control_ok is True:
            tail = f", 공용 DNS {ctl.get('server')}은 응답함"
        elif control_ok is False:
            tail = f", 공용 DNS {ctl.get('server')}도 응답 없음"
        return Finding(ID, NAME, Status.PROBLEM, f"조회 실패, {server_txt}{tail}", evidence=ev + tail, metrics=m)
    if success < total:
        return Finding(ID, NAME, Status.WARNING, f"일부 실패 {success}/{total} ({', '.join(failed)}), {server_txt}",
                       evidence=ev, metrics=m)
    if not primary_ok and len(servers) > 1:
        return Finding(ID, NAME, Status.WARNING, f"주 DNS {servers[0]} 응답 없음, 보조 DNS로 성공 ({mode_ko})",
                       evidence=ev, metrics=m)
    if avg is not None and avg > config.DNS_FAST_MS:
        return Finding(ID, NAME, Status.WARNING, f"느림 평균 {avg}ms, {server_txt}", evidence=ev, metrics=m)
    return Finding(ID, NAME, Status.NORMAL, f"성공 {success}/{total}, 평균 {avg}ms ({mode_ko})", evidence=ev, metrics=m)
