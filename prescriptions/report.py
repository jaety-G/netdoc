"""P13 신고서와 P12 방화벽 안내: 설정을 바꾸지 않고 사람이 읽을 글을 만든다."""
from __future__ import annotations

from datetime import datetime

from checks.models import Finding, Status

_LOC = {
    "C01": "내 노트북 (와이파이 장치)", "C02": "내 노트북 ↔ 공유기 (무선 연결)", "C03": "공유기의 주소 배정(DHCP)",
    "C04": "내 노트북 ↔ 공유기", "C05": "공유기 너머 (학교망·통신사 구간)", "C06": "DNS 서버 (주소 찾기)",
    "C07": "웹 사이트 접속",
}


def build_report(run_id: str, findings: list[Finding], final: dict, version: str = "") -> str:
    f = {x.id: x for x in findings}

    def m(c):
        return f[c].metrics if c in f else {}

    def line(c):
        return f"  - {f[c].llm_line()}" if c in f and f[c].status != Status.ERROR else None

    root = final.get("root_cause_check") or ""
    w, ip, gw, ext, dns = m("C02"), m("C03"), m("C04"), m("C05"), m("C06")
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    out = [
        "[네트워크 장애 신고서]",
        f"작성: {now}, 넷닥{(' ' + version) if version else ''} 자동 진단 (진단 번호 {run_id})",
        "",
        "1. 접속 환경",
        f"  - 와이파이: {w.get('ssid') or '알 수 없음'}"
        + (f" (AP {w['bssid']})" if w.get("bssid") else "")
        + (f", {w.get('band')} 채널 {w.get('channel')}" if w.get("band") else "")
        + (f", 신호 {w.get('signal')}%" if w.get("signal") is not None else ""),
        f"  - 받은 주소: IP {ip.get('address') or '없음'}/{ip.get('prefix') or '-'}, 게이트웨이 {ip.get('gateway') or '없음'}, "
        f"DNS {', '.join(ip.get('dns_servers') or []) or '없음'} ({'수동' if ip.get('dns_mode') == 'manual' else '자동으로 받음'})",
        "",
        "2. 문제 위치",
        f"  - {_LOC.get(root, root or '확인 필요')}: {final.get('cause', '')}",
    ]
    if gw.get("target"):
        out.append(f"  - 공유기({gw['target']})까지: 손실 {gw.get('loss_pct'):g}%, 평균 {gw.get('avg_ms')}ms "
                   f"→ {'정상' if f['C04'].status == Status.NORMAL else '이상'}")
    if ext.get("target"):
        out.append(f"  - 외부({ext['target']})까지: {ext.get('received')}/{ext.get('sent')}회 응답, 손실 {ext.get('loss_pct'):g}%")
    if dns.get("servers"):
        out.append(f"  - DNS 서버 {', '.join(dns['servers'])}: 이름 조회 {dns.get('success')}/{dns.get('total')} 성공")
    out += [
        "  - 이 노트북의 설정(프록시·hosts·방화벽)에는 이상이 없어, 노트북 쪽에서 고칠 수 있는 문제가 아닌 것으로 판단함"
        if f.get("C08") and f["C08"].status == Status.NORMAL else "  - 노트북 설정도 함께 확인 필요",
        "",
        "3. 요청 사항",
        "  - 위 위치(공유기 너머 또는 DNS 서버)의 점검을 요청드립니다.",
        "",
        "4. 측정 근거 (넷닥 기본 검사)",
    ]
    out += [x for x in (line(c) for c in ["C01", "C02", "C03", "C04", "C05", "C06", "C07", "C08"]) if x]
    out += ["", "※ 이 신고서는 이 PC에서 자동으로 만들어졌으며, 신고서 자체는 외부로 전송되지 않습니다. (외부 AI인 Gemini를 켠 경우에만 원인 분석을 위해 검사 요약이 Google로 전송됩니다.)"]
    return "\n".join(out)


def firewall_guide(findings: dict) -> str:
    c08 = findings.get("C08")
    rules = (c08.metrics.get("firewall_blocks") if c08 else None) or []
    hit = (c08.metrics.get("addr_block_hit") if c08 else None) or []
    port = (c08.metrics.get("port_block_hit") if c08 else None) or []
    names = ", ".join(f"'{r}'" for r in rules) or "(규칙 이름을 찾지 못함)"
    kinds = {i.get("kind") for i in (c08.metrics.get("issues") or [])} if c08 else set()
    if port and not rules:
        names = ", ".join(f"'{r}'" for r in port)
        head = [f"모든 프로그램의 DNS(53번 포트)를 막는 방화벽 규칙이 있습니다: {names}",
                "그래서 사이트 주소를 찾지 못해 인터넷이 안 됩니다. 보안 프로그램이나 관리 정책이 만든 규칙일 수 있어 "
                "넷닥이 자동으로 지우지 않습니다. 직접 확인해 주세요."]
    elif hit and not rules:
        names = ", ".join(f"'{r}'" for r in hit)
        sites = ", ".join(c08.metrics.get("addr_block_sites") or [])
        head = [f"특정 사이트의 주소를 막는 방화벽 규칙이 있습니다: {names}" + (f" (막힌 사이트: {sites})" if sites else ""),
                "보안 프로그램이나 자녀 보호 기능이 만든 규칙일 수 있어 넷닥이 자동으로 지우지 않습니다. 직접 확인해 주세요."]
    elif "firewall_ping" in kinds and "firewall" not in kinds:
        head = [f"나가는 ping(ICMP)만 막는 방화벽 규칙이 있습니다: {names}",
                "웹과 인터넷은 정상이라 꼭 고칠 필요는 없습니다. ping이 필요한 프로그램(게임 지연 표시, 원격 지원 등)이 "
                "안 될 때만 끄세요. 보안 프로그램이 만든 규칙일 수 있어 넷닥이 자동으로 지우지 않습니다."]
    else:
        head = [f"브라우저의 인터넷 연결을 막는 방화벽 규칙이 있습니다: {names}",
                "보안 프로그램(백신)이 만든 규칙일 수 있어 넷닥이 자동으로 지우지 않습니다. 직접 확인해 주세요."]
    return "\n".join([
        *head,
        "",
        "1. 시작 메뉴에서 'Windows 보안'을 엽니다",
        "2. 방화벽 및 네트워크 보호 > 고급 설정",
        "3. 왼쪽에서 '아웃바운드 규칙'을 누릅니다",
        f"4. {names} 규칙을 찾아 오른쪽 클릭 > '규칙 사용 안 함'",
        "5. 넷닥에서 다시 진단합니다",
    ])


def captive_guide(findings: dict) -> str:
    c07 = findings.get("C07")
    url = (c07.metrics.get("portal_url") if c07 else "") or "http://www.msftconnecttest.com/redirect"
    return "\n".join([
        "이 와이파이는 로그인(약관 동의·학번 입력 등)을 해야 인터넷이 열립니다.",
        f"1. 브라우저에서 이 주소를 엽니다: {url}",
        "2. 나오는 로그인 화면에서 로그인하거나 동의합니다",
        "3. 넷닥에서 다시 진단합니다",
    ])
