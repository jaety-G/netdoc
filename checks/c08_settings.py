"""C08 이상 설정: 인터넷을 막을 수 있는 PC 설정 (프록시·WinHTTP·환경 변수, hosts, 방화벽, 경로, NRPT)."""
from __future__ import annotations

import ntpath
import re

from . import config
from .models import Finding, Status, error_finding
from .util import as_list

ID, NAME = "C08", "프록시·hosts·방화벽"


PREFETCH = (("settings", {}),)   # 기준 정보 없이 읽는 설정 (프록시·hosts·경로·방화벽)


def collect(env, ctx: dict) -> dict:
    data = env.cmd("settings").data
    ip = ctx.get("ip") or {}
    gws = [g for g in as_list(ip.get("gateways")) if g]
    return data | {"watch_domains": list(config.WATCH_DOMAINS), "wifi_index": (ctx.get("adapter") or {}).get("index"),
                   "wifi_gateway": gws[0] if gws else None, "dns_servers": [d for d in as_list(ip.get("dns_servers")) if d]}


def _matches(name: str, domain: str) -> bool:
    n = name.lower().rstrip(".")
    d = domain.lower()
    return n == d or n.endswith("." + d)


def check_proxy(p: dict | None) -> list[tuple[str, str, str]]:
    out = []
    if not p:
        return out
    if p.get("enabled") and p.get("server"):
        if p.get("reachable") is False:
            out.append(("problem", "proxy", f"프록시 {p.get('host')}:{p.get('port')} 응답 없음"))
        else:
            out.append(("warning", "proxy", f"프록시 사용 중 {p.get('server')}"))
    if p.get("pac"):
        out.append(("warning", "proxy", f"자동 프록시 스크립트 {p.get('pac')}"))
    return out


def hosts_hits(h: dict | None, watch: list[str]) -> list[dict]:
    """주요 사이트를 고정한 hosts 줄 (P11이 이 줄 번호만 주석 처리한다)."""
    hits = []
    for e in as_list((h or {}).get("entries")):
        names = [str(n) for n in as_list(e.get("names"))]
        hit = [n for n in names if any(_matches(n, d) for d in watch)]
        if hit:
            hits.append({"line": e.get("line"), "ip": str(e.get("ip", "")), "names": hit})
    return hits


def check_hosts(h: dict | None, watch: list[str]) -> list[tuple[str, str, str]]:
    out = []
    if not h:
        return out
    blocked, strange = [], []
    for e in as_list(h.get("entries")):
        ip = str(e.get("ip", ""))
        names = [str(n) for n in as_list(e.get("names"))]
        hit = [n for n in names if any(_matches(n, d) for d in watch)]
        if hit:
            blocked.append(f"{', '.join(hit)} → {ip} ({e.get('line')}번째 줄)")
            continue
        unknown = [n for n in names if n.lower() not in config.HOSTS_KNOWN_NAMES]
        if unknown:
            strange.append(f"{', '.join(unknown)} → {ip}")
    for b in blocked:
        out.append(("problem", "hosts", f"hosts 고정: {b}"))
    if strange:
        out.append(("warning", "hosts", f"hosts 낯선 항목 {len(strange)}개 (예: {strange[0]})"))
    return out


def check_firewall(fw: dict | None) -> list[tuple[str, str, str]]:
    out = []
    if not fw:
        return out
    active = {str(c).lower().replace("domainauthenticated", "domain") for c in as_list(fw.get("active_categories"))}
    for p in as_list(fw.get("profiles")):
        if (str(p.get("enabled")).lower() == "true" and str(p.get("default_outbound")).lower() == "block"
                and (not active or str(p.get("name")).lower() in active)):
            out.append(("problem", "firewall_default", f"방화벽 {p.get('name')} 프로필이 나가는 연결을 기본 차단"))
    for r in as_list(fw.get("outbound_block_rules")):
        prog = str(r.get("program") or "")
        exe = ntpath.basename(prog).lower()
        port = str(r.get("remote_port") or "Any")
        ports = set(re.split(r"[\s,]+", port.strip()))
        addr = str(r.get("remote_addr") or "Any")
        proto = str(r.get("protocol") or "Any").upper()
        if proto in ("ICMPV4", "ICMPV6", "1", "58"):
            # ping만 막는 규칙: 웹은 되고 ping 검사(C04·C05)만 실패로 보인다. 웹 차단으로 적으면 AI가 그대로 믿음
            # (실제 PC 11/8 F27: 'ping 차단'을 '모든 프로그램의 웹 연결 차단'으로 적어 AI 설명이 틀렸음)
            if prog in ("", "Any") and addr == "Any":
                out.append(("warning", "firewall_ping",
                            f"방화벽 규칙 '{r.get('name')}'이 나가는 ping(ICMP)만 막음: 웹 연결에는 영향 없고, "
                            "공유기·외부 ping 검사는 실패로 나옴", r.get("name")))
            continue
        if exe in config.BROWSER_EXES:
            out.append(("problem", "firewall", f"방화벽 규칙 '{r.get('name')}'이 {exe} 나가는 연결 차단",
                        r.get("name")))
        elif (prog in ("", "Any") and not r.get("package") and addr == "Any"
              and ports & {"Any", "443", "80"}):
            out.append(("problem", "firewall", f"방화벽 규칙 '{r.get('name')}'이 모든 프로그램의 웹 연결(포트 {port}) 차단",
                        r.get("name")))
    return out


def check_other_proxies(raw: dict) -> list[tuple[str, str, str]]:
    out = []
    w = raw.get("winhttp") or {}
    if w.get("enabled") and w.get("server"):
        if w.get("reachable") is False:
            out.append(("problem", "winhttp_proxy", f"WinHTTP 프록시 {w['server']} 응답 없음 (Windows 업데이트·일부 앱)"))
        else:
            out.append(("warning", "winhttp_proxy", f"WinHTTP 프록시 사용 중 {w['server']}"))
    for e in as_list(raw.get("env_proxy")):
        if e.get("reachable") is False:
            out.append(("problem", "env_proxy", f"환경 변수 {e.get('name')}={e.get('value')} 응답 없음 (git·pip 등)"))
        else:
            out.append(("warning", "env_proxy", f"환경 변수 {e.get('name')}={e.get('value')}"))
    for r in as_list(raw.get("nrpt"))[:1]:
        out.append(("warning", "nrpt", f"DNS 정책 규칙(NRPT) {len(as_list(raw.get('nrpt')))}개: {r.get('namespace')} → {r.get('servers')}"))
    return out


def bad_routes(raw: dict) -> tuple[list[dict], list[str]]:
    """인터넷 경로를 가로채는 수동 경로(P20이 지움)와 다른 연결이 기본 경로를 차지한 경우(안내)."""
    routes = as_list(raw.get("routes"))
    idx, gw = raw.get("wifi_index"), raw.get("wifi_gateway")
    targets = {config.EXTERNAL_TARGET, config.EXTERNAL_FALLBACK, *[str(x) for x in as_list(raw.get("dns_servers"))]}
    removable, notes = [], []
    for r in routes:
        dest, nh = str(r.get("dest", "")), str(r.get("next_hop", ""))
        if dest == "0.0.0.0/0" or "/" not in dest:
            continue
        plen = int(dest.split("/")[1])
        host = dest.split("/")[0]
        if (1 <= plen <= 8) or (plen == 32 and host in targets and nh != gw):
            removable.append({"dest": dest, "next_hop": nh, "index": r.get("index"), "alias": r.get("alias")})
    defaults = [r for r in routes if r.get("dest") == "0.0.0.0/0"]
    mine = [r for r in defaults if r.get("index") == idx]
    if mine:
        best = min(int(r.get("metric") or 0) for r in mine)
        for r in defaults:
            if r.get("index") != idx and str(r.get("if_status")) == "Up" and int(r.get("metric") or 0) < best:
                notes.append(f"다른 연결 '{r.get('alias')}'이(가) 인터넷 기본 경로를 먼저 차지 (VPN·가상 어댑터일 수 있음)")
    return removable, notes


def judge(raw: dict) -> Finding:
    errs = as_list(raw.get("errors"))
    if errs and not any(raw.get(k) for k in ("proxy", "hosts", "firewall")):
        return error_finding(ID, NAME, "; ".join(map(str, errs)))
    watch = raw.get("watch_domains") or config.WATCH_DOMAINS
    fw_items = check_firewall(raw.get("firewall"))
    fw_rules = [it[3] for it in fw_items if len(it) > 3]
    routes_bad, route_notes = bad_routes(raw)
    items = (check_proxy(raw.get("proxy")) + check_other_proxies(raw) + check_hosts(raw.get("hosts"), watch)
             + [it[:3] for it in fw_items]
             + [("warning", "route", f"수동 경로 {r['dest']} → {r['next_hop']} ({r['alias']})") for r in routes_bad]
             + [("warning", "route_other", t) for t in route_notes])
    rules = as_list((raw.get("firewall") or {}).get("outbound_block_rules"))
    flagged = set(fw_rules)
    # 판정에 걸리지 않은 나가는 차단 규칙 (특정 주소·포트·프로그램만): AI 정밀 진단이 실패한 사이트 주소와 맞춰 본다
    other_rules = [{"name": r.get("name"), "program": ntpath.basename(str(r.get("program") or "")) or "Any",
                    "protocol": r.get("protocol") or "Any", "remote_port": r.get("remote_port") or "Any",
                    "remote_addr": r.get("remote_addr") or "Any"}
                   for r in rules if r.get("name") not in flagged][:40]
    m = {
        "proxy_enabled": bool((raw.get("proxy") or {}).get("enabled")),
        "proxy_server": (raw.get("proxy") or {}).get("server") or "",
        "hosts_entries": len(as_list((raw.get("hosts") or {}).get("entries"))),
        "outbound_block_rules": len(rules),
        "issues": [{"level": lv, "kind": k, "text": t} for lv, k, t in items],
        "problem_kinds": sorted({k for lv, k, _ in items if lv == "problem"}),
        "hosts_blocked": hosts_hits(raw.get("hosts"), watch),
        "firewall_blocks": fw_rules,
        "other_block_rules": other_rules,
        "proxy_reachable": (raw.get("proxy") or {}).get("reachable"),
        "bad_routes": routes_bad,
        "kinds": sorted({k for _, k, _ in items}),
    }
    if errs:
        m["errors"] = errs
    if not items:
        return Finding(ID, NAME, Status.NORMAL, "없음 (프록시 꺼짐, hosts 이상 없음, 차단 규칙 없음)",
                       evidence=f"hosts 항목 {m['hosts_entries']}개, 나가는 연결 차단 규칙 {len(rules)}개(브라우저·전체 차단 아님)",
                       metrics=m)
    problems = [t for lv, _, t in items if lv == "problem"]
    warnings = [t for lv, _, t in items if lv == "warning"]
    status = Status.PROBLEM if problems else Status.WARNING
    summary = ", ".join(problems or warnings)
    return Finding(ID, NAME, status, summary, evidence="; ".join(problems + warnings), metrics=m)
