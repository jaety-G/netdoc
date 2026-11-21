"""AI 정밀 진단의 추가 검사 (읽기 전용).

규칙이 '짐작'일 때 AI가 원인 후보를 세우고, 그걸 가릴 추가 검사를 아래 목록에서 최대 3개 고른다.
넷닥이 도구 게이트웨이로 실행하고, 결과를 한 줄씩 글로 만들어 AI의 두 번째 판단에 넘긴다.
설정을 바꾸는 검사는 없다. AI는 ID만 고르고 명령·인자는 여기서 정한다.
"""
from __future__ import annotations

import ipaddress
from typing import Callable

from checks import config

SITES = ["www.youtube.com", "www.google.com", "www.naver.com", "www.daum.net", "www.kakao.com",
         "www.microsoft.com", "www.cloudflare.com"]

PROBES = {
    "sites": ("사이트별 연결", "유튜브·구글·네이버·다음·카카오 등 7곳의 주소를 찾고 직접 연결해 봄. 일부 사이트만 막혔는지, 그 주소"),
    "firewall": ("방화벽 규칙 자세히", "특정 주소·포트·프로그램만 막는 나가는 차단 규칙과, 그중 연결이 실패한 사이트 주소를 막는 규칙"),
    "path": ("경로 추적", f"{config.EXTERNAL_TARGET}까지 처음 6구간. 공유기 다음 어디서 끊기는지"),
    "mtu": ("큰 패킷 시험", "조각내지 않은 큰 패킷이 지나가는지. 일부 사이트만 느리거나 안 열리는 MTU 문제"),
    "dns": ("DNS 비교", "받은 DNS와 공용 DNS(1.1.1.1, 8.8.8.8)의 응답과 속도 비교"),
    "school": ("안양대 사이트 비교", "안양대 홈페이지(anyang.ac.kr)와 포털을 바깥 사이트(네이버·구글)와 나란히 열어 봄. 학교 쪽만 안 되는지, 학교 주소만 못 찾는지"),
    "ports": ("포트별 연결", "1.1.1.1·8.8.8.8의 DNS(53번)와 웹(443번) 포트에 직접 연결해 봄. 특정 포트만 막혔는지"),
}
PORT_TARGETS = ["1.1.1.1:53", "8.8.8.8:53", "1.1.1.1:443", "8.8.8.8:443"]
MAX_PROBES = 3

RunFn = Callable[..., dict]       # (명령 ID, **인자) → 원자료. 실제는 Gateway.run(...).data, 시뮬레이션은 미리 만든 값


def catalog_text(ids: list[str] | None = None) -> str:
    return "\n".join(f"{k}: {name}. {desc}" for k, (name, desc) in PROBES.items() if ids is None or k in ids)


def _ports(spec) -> set[int]:
    """방화벽 규칙의 원격 포트 '53', '53,80', '1000-2000', 'Any' → 숫자 집합 (Any는 빈 집합: 포트를 가리지 않음)"""
    out: set[int] = set()
    for part in str(spec or "").replace(" ", ",").split(","):
        part = part.strip()
        try:
            if "-" in part:
                lo, hi = (int(x) for x in part.split("-", 1))
                if 0 < lo <= hi <= 65535 and hi - lo <= 1024:
                    out |= set(range(lo, hi + 1))
            elif part.isdigit():
                out.add(int(part))
        except ValueError:
            continue
    return out


def _covers(rule_addr: str, ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for part in str(rule_addr or "").replace(" ", ",").split(","):
        part = part.strip()
        if not part or part.lower() == "any":
            continue
        try:
            if "-" in part:
                lo, hi = (ipaddress.ip_address(x.strip()) for x in part.split("-", 1))
                if lo <= a <= hi:
                    return True
            elif a in ipaddress.ip_network(part, strict=False):
                return True
        except ValueError:
            continue
    return False


def run_probes(ids: list[str], run: RunFn, findings: dict, ctx: dict, prior: list[dict] | None = None) -> list[dict]:
    """반환: [{id, name, raw, text}] (sites를 먼저 돌려 firewall이 실패한 사이트 주소를 쓸 수 있게)
    prior: 앞 단계에서 이미 한 추가 검사 (AI가 이어서 고를 때). 다시 하지 않고 그 결과를 쓴다"""
    done = {r["id"]: r for r in prior or []}
    ids = [i for i in dict.fromkeys(ids) if i in PROBES and i not in done][:MAX_PROBES]
    if "firewall" in ids and "sites" not in ids and "sites" not in done:
        ids = ["sites"] + ids                    # 주소를 알아야 규칙과 맞춰 볼 수 있음 (최대 개수에 안 셈)
    ids.sort(key=lambda i: i != "sites")
    out, sites = [], (done.get("sites") or {}).get("raw")
    i = 0
    while i < len(ids):
        pid = ids[i]
        i += 1
        try:
            raw, text = _one(pid, run, findings, ctx, sites)
        except Exception as e:  # 추가 검사 하나가 실패해도 나머지로 판단
            raw, text = {"error": str(e)}, f"실행 실패: {e}"
        if pid == "sites":
            sites = raw
            # 연결이 실패한 사이트가 있고 특정 주소를 막는 규칙이 있으면 규칙 대조를 붙인다 (이미 모은 정보라 비용 없음)
            failed = any(s.get("dns_ok") and not s.get("tcp_ok") for s in raw.get("sites") or [])
            rules = (findings["C08"].metrics if "C08" in findings else {}).get("other_block_rules")
            if failed and rules and "firewall" not in ids and "firewall" not in done:
                ids.append("firewall")
        out.append({"id": pid, "name": PROBES[pid][0], "raw": raw, "text": text})
    return out


def _one(pid: str, run: RunFn, findings: dict, ctx: dict, sites: dict | None) -> tuple[dict, str]:
    if pid == "sites":
        raw = run("probe_sites", Hosts=SITES) or {}
        lines = []
        for s in raw.get("sites") or []:
            if not s.get("dns_ok"):
                lines.append(f"{s['host']}: 주소 찾기 실패")
            elif s.get("tcp_ok"):
                lines.append(f"{s['host']} ({s.get('ip')}): 연결됨 {s.get('ms')}ms")
            else:
                lines.append(f"{s['host']} ({s.get('ip')}): 연결 실패")
        return raw, "; ".join(lines) or "결과 없음"
    if pid == "firewall":
        c8 = findings["C08"].metrics if "C08" in findings else {}
        rules = c8.get("other_block_rules") or []
        failed = [s for s in (sites or {}).get("sites") or [] if s.get("dns_ok") and not s.get("tcp_ok")]
        hits = []
        for r in rules:
            covered = sorted({s["host"] for s in failed for ip in (s.get("ips") or [s.get("ip")])
                              if ip and _covers(r.get("remote_addr"), ip)})
            if covered:
                n_addr = len([x for x in str(r.get("remote_addr") or "").replace(",", " ").split() if x])
                hits.append({"rule": r["name"], "n_addr": n_addr, "sites": covered})
        if hits and "C08" in findings:
            # 처방 P12(방화벽 안내)가 이 규칙을 가리킬 수 있게 검사 결과에 붙인다 → 규칙 진단도 이 사실로 확정
            c8["addr_block_hit"] = [h["rule"] for h in hits]
            c8["addr_block_sites"] = sorted({x for h in hits for x in h["sites"]})
        # DNS(53번 포트)를 막는 규칙: 주소 찾기가 실패하는데 이런 규칙이 있으면 그게 원인 (11/11 시험 세트 H2)
        dns_bad = "C06" in findings and findings["C06"].status.value == "problem"
        port_hits = [{"rule": r["name"], "protocol": r.get("protocol") or "Any"} for r in rules
                     if 53 in _ports(r.get("remote_port")) and str(r.get("program") or "Any") in ("Any", "")]
        if port_hits and dns_bad and "C08" in findings:
            c8["port_block_hit"] = [h["rule"] for h in port_hits]
        raw = {"rules": rules, "hits": hits, "port_hits": port_hits}
        lines = []
        if hits:
            # 주소 목록은 넣지 않는다: 실제 PC(11/8)에서 주소 수십 개가 들어가 AI 입력이 길어지고(답 150초) 판단이 흐려졌음
            lines += [f"규칙 '{h['rule']}'이 연결 실패한 {', '.join(h['sites'])}의 주소를 막음 (주소 범위 {h['n_addr']}개)"
                      for h in hits]
        if port_hits:
            lines += [f"규칙 '{h['rule']}'이 모든 프로그램의 53번 포트(DNS, {h['protocol']})를 막음" for h in port_hits]
        if lines:
            text = "; ".join(lines)
        elif rules:
            text = f"특정 주소·포트·프로그램을 막는 규칙 {len(rules)}개, 연결 실패한 사이트 주소를 막는 규칙은 없음"
        else:
            text = "특정 주소·포트·프로그램을 막는 나가는 차단 규칙 없음"
        return raw, text
    if pid == "path":
        raw = run("probe_path", Target=config.EXTERNAL_TARGET, MaxHops=6) or {}
        hops = [f"{h['ttl']}구간 {h.get('addr') or '*'}" + (f" {h['ms']}ms" if h.get("ms") is not None and h.get("addr") else "")
                for h in raw.get("hops") or []]
        return raw, ", ".join(hops) + (" → 도착" if raw.get("reached") else " → 도착 못 함")
    if pid == "mtu":
        raw = run("probe_mtu", Target=config.EXTERNAL_TARGET) or {}
        best = raw.get("largest_ok") or 0
        if best >= 1472:
            text = "1500바이트 패킷까지 지나감 (MTU 정상)"
        elif best >= 1372:
            # 1480·1492 같은 값은 PPPoE·IPv6 터널 회선에서 흔하고 보통 문제를 일으키지 않음 (실제 PC 11/8: 1480을 원인으로 오판)
            text = f"경로 MTU 약 {best + 28}: 1500보다 조금 작지만 흔한 값이라 보통 문제 없음"
        elif best:
            text = f"조각내지 않은 패킷은 {best}바이트까지만 지나감 (경로 MTU 약 {best + 28}, 큰 패킷이 사라짐: 일부 사이트 문제 가능)"
        else:
            text = "큰 패킷 시험 ping이 모두 실패 (ping이 막혔을 수 있음)"
        return raw, text
    if pid == "dns":
        cur = list((findings["C06"].metrics if "C06" in findings else {}).get("servers") or [])[:1]
        servers = list(dict.fromkeys(cur + ["1.1.1.1", "8.8.8.8"]))[:3]
        raw = run("dns", Servers=servers, Names=list(config.DNS_NAMES[:2]) + ["www.youtube.com"]) or {}
        parts = []
        for sv in servers:
            rs = [r for r in raw.get("results") or [] if r.get("server") == sv]
            ok = [r for r in rs if r.get("ok")]
            ms = sorted(r.get("ms") or 0 for r in ok)
            parts.append(f"{sv}: 성공 {len(ok)}/{len(rs)}" + (f", 중간 {ms[len(ms) // 2]}ms" if ms else ""))
        return raw, "; ".join(parts)
    if pid == "school":
        from modes import school
        v = school.judge(school.collect(run, findings), findings)
        if "C07" in findings:
            findings["C07"].metrics["school"] = {k: v[k] for k in ("kind", "title", "school_ok", "school_n")}
        return v, school.text(v)
    if pid == "ports":
        raw = run("probe_ports", Targets=PORT_TARGETS) or {}
        ps = raw.get("ports") or []
        text = "; ".join(f"{p['target']} {'연결됨' if p.get('ok') else '연결 실패'}" for p in ps) or "결과 없음"
        dns_ok = [p for p in ps if p.get("port") == 53 and p.get("ok")]
        web_ok = [p for p in ps if p.get("port") == 443 and p.get("ok")]
        if ps and not dns_ok and web_ok:
            text += " → 같은 서버에 웹 포트는 되는데 DNS 포트(53)만 막힘"
        elif ps and not dns_ok and not web_ok:
            text += " → 바깥 서버에 직접 연결이 모두 안 됨"
        return raw, text
    raise ValueError(f"없는 추가 검사: {pid}")


# 추가 검사가 검사 결과(C08)에 붙이는 사실. 처방을 해 보고 다시 검사하면 새 검사 결과가 되므로 옮겨 붙인다
# (방화벽 규칙은 주소 기억 지우기 같은 처방으로 바뀌지 않음)
FACT_KEYS = ("addr_block_hit", "addr_block_sites", "port_block_hit")


def carry_facts(src: list, dst: list) -> bool:
    s = next((f for f in src if f.id == "C08"), None)
    d = next((f for f in dst if f.id == "C08"), None)
    if s is None or d is None or s is d:
        return False
    moved = False
    for k in FACT_KEYS:
        if s.metrics.get(k) and not d.metrics.get(k):
            d.metrics[k] = s.metrics[k]
            moved = True
    return moved


def results_text(results: list[dict]) -> str:
    if not results:
        return ""
    return "\n[추가 검사]\n" + "\n".join(f"{r['id']} {r['name']}: {r['text']}" for r in results)
