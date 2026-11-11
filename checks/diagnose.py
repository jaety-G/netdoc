"""규칙 진단: 검사 결과만으로 뿌리 원인과 처방을 고른다.

- netdoc(LLM) 출력과 같은 형식이라 그대로 바꿔 끼울 수 있다
- 쓰임: ① LLM이 실패·형식 오류일 때 대체 ② 화면의 큰 진단명 ③ 검증 실험의 '넷닥 규칙만' 비교군
- 규칙은 Modelfile의 대표 패턴 8가지와 같다
"""
from __future__ import annotations

from .models import Finding, Status

MAIN = ["C01", "C02", "C03", "C04", "C05", "C06", "C07"]
_P24_SAY = "같은 이름의 와이파이 중 신호가 더 센 공유기로 옮겨 붙을게요. 몇 초 동안 끊겼다가 다시 연결돼요."
STATUS_KO = {Status.NORMAL: "정상", Status.WARNING: "주의", Status.PROBLEM: "문제"}

# 규칙이 '짐작'으로 처방을 고르는 진단 (원인 후보가 여럿이거나 검사값 하나로 가려지지 않음).
# 자동 모드(A)에서는 이런 진단일 때 AI가 원인을 다시 따지고 처방을 고른다. 나머지는 '확정': 규칙이 결정.
UNSURE = {
    "공유기와 통신 안 됨", "무선 구간 패킷 손실", "DNS 서버 응답 없음", "DNS 응답 불안정", "웹 접속 실패 (원인 미확인)",
    "잦은 끊김", "공유기 너머 구간 문제", "게이트웨이 주소 없음", "IP 주소를 받지 못함", "와이파이 드라이버 오류",
    "와이파이 신호 보통", "와이파이 신호 약함", "일부 외부 주소만 응답 없음",
}


def rule_diagnosis(findings: list[Finding]) -> dict:
    f = {x.id: x for x in findings}

    def st(i):
        return f[i].status if i in f else None

    def P(i):
        return st(i) == Status.PROBLEM

    def W(i):
        return st(i) == Status.WARNING

    def m(i) -> dict:
        return f[i].metrics if i in f else {}

    def result(status, title, root, cause, evidence, prescriptions, explain, fixable=True):
        if root in MAIN:
            above = MAIN[MAIN.index(root) + 1:]
        elif root == "C08":
            above = ["C07"]
        else:
            above = []
        consequences = [i for i in above if (P(i) or W(i)) and i not in evidence]
        return {
            "status": STATUS_KO[status], "title": title, "root_cause_check": root, "cause": cause,
            "evidence": evidence, "consequences": consequences, "fixable": fixable,
            "prescriptions": prescriptions[:3], "explain": explain, "source": "rule",
            # 같은 이름의 더 센 공유기가 보이는 신호 문제는 원인이 분명함 (P24)
            "sure": (title not in UNSURE or (root == "C02" and "P24" in prescriptions)
                     # 공유기가 ping에 전혀 응답하지 않고 웹도 안 됨: 진짜로 끊긴 것 (ping만 막힌 경우는 웹이 됨, 위에서 따로 판정)
                     # → AI 없이 재연결부터 (실제 PC 11/9 학교: AI가 '공유기까지 정상'이라고 잘못 보고 3분 넘게 씀)
                     or (title == "공유기와 통신 안 됨" and st("C07") == Status.PROBLEM)),
        }

    PB = Status.PROBLEM
    c08_all = {i.get("kind") for i in m("C08").get("issues", [])}

    # ---------- 모든 연결을 막는 PC 설정은 아래 계층 실패보다 먼저 본다
    if "firewall_default" in (m("C08").get("problem_kinds") or []):
        return result(PB, "방화벽이 모든 나가는 연결을 막음", "C08",
                      f"Windows 방화벽이 나가는 연결을 기본으로 차단하고 있습니다: {f['C08'].summary}", ["C08"], ["P23"],
                      "방화벽의 기본 설정을 원래대로 되돌리면 인터넷이 다시 될 거예요.")

    # ---------- 방화벽이 ping만 막음: 웹·DNS는 되는데 ping 검사(C04·C05)만 실패. 인터넷은 정상
    # (실제 PC 11/8 F27: 규칙은 '공유기와 통신 안 됨'으로 보고 재연결·어댑터 재시작을 골랐고, AI가 방화벽을 짚었음)
    ping_dead = m("C04").get("received") == 0 or (P("C05") and not m("C05").get("received"))
    if "firewall_ping" in c08_all and ping_dead and st("C06") == Status.NORMAL and st("C07") == Status.NORMAL:
        names = ", ".join(f"'{n}'" for n in m("C08").get("firewall_blocks") or []) or "차단 규칙"
        return result(Status.WARNING, "방화벽이 ping만 막음 (인터넷은 정상)", "C08",
                      f"방화벽 규칙 {names}이 나가는 ping을 막아 공유기·외부 ping 검사(C04·C05)가 실패로 나왔습니다. "
                      "주소 찾기와 웹 접속은 정상입니다.", ["C08", "C04", "C05"], ["P12"],
                      "인터넷은 정상이에요. ping이 필요한 프로그램(게임 지연 표시, 원격 지원 등)이 안 될 때만 이 규칙을 끄세요.")

    # ---------- C01 어댑터
    if P("C01"):
        c1 = m("C01")
        if c1.get("pnp_disabled"):
            return result(PB, "와이파이 장치가 꺼져 있음 (장치 관리자)", "C01",
                          "장치 관리자에서 와이파이 장치가 '사용 안 함'으로 되어 있습니다.", ["C01"], ["P07"],
                          "와이파이 장치를 다시 켜면 연결될 거예요.")
        if c1.get("driver_error"):
            return result(PB, "와이파이 드라이버 오류", "C01", f"와이파이 장치에 드라이버 오류가 있습니다 ({f['C01'].summary}).",
                          ["C01"], ["P07"], "장치를 다시 시작해 볼게요. 계속되면 드라이버를 다시 설치해야 해요(인터넷 필요).")
        if m("C01").get("present") is False or "없음" in f["C01"].summary:
            return result(PB, "와이파이 장치를 찾을 수 없음", "C01",
                          "Windows가 와이파이 어댑터를 인식하지 못하고 있습니다.", ["C01"], [],
                          "장치 관리자에서 와이파이 드라이버를 확인해야 해요. 드라이버 설치는 인터넷이 필요해 넷닥이 대신할 수 없어요.",
                          fixable=False)
        return result(PB, "와이파이 어댑터 꺼짐", "C01", "와이파이 어댑터가 '사용 안 함' 상태입니다.", ["C01"],
                      ["P07"], "꺼져 있는 와이파이 어댑터를 다시 켜면 연결될 거예요.")

    # ---------- C02 와이파이 연결
    if P("C02"):
        mm = m("C02")
        if mm.get("wlansvc_stopped"):
            return result(PB, "와이파이 서비스가 꺼져 있음", "C02",
                          "와이파이를 관리하는 Windows 서비스(WLAN AutoConfig)가 꺼져 있어 와이파이를 쓸 수 없습니다.",
                          ["C02"], ["P15", "P06"], "서비스를 다시 켜면 저장된 와이파이에 다시 연결될 거예요.")
        if mm.get("radio_hw_off"):
            return result(PB, "무선 스위치가 꺼져 있음", "C02", "노트북의 무선 하드웨어 스위치(Fn 키 등)가 꺼져 있습니다.",
                          ["C02"], [], "키보드의 비행기 모양 키(Fn+F키)나 옆면 스위치로 무선을 켜 주세요.", fixable=False)
        if mm.get("radio_off") or str(mm.get("wifi_radio", "")).lower() == "off":
            return result(PB, "와이파이가 꺼져 있음", "C02", "비행기 모드이거나 와이파이가 꺼져 있습니다.",
                          ["C02"], ["P14", "P06"], "와이파이를 켜고 저장된 와이파이에 연결해 볼게요.")
        if not mm.get("connected"):
            return result(PB, "와이파이 연결 안 됨", "C02", "어댑터는 켜져 있지만 와이파이에 연결되어 있지 않습니다.",
                          ["C02"], ["P06"], "저장된 와이파이에 다시 연결해 볼게요.")
        b = mm.get("better_bss")
        if b:
            return result(PB, "와이파이 신호 약함", "C02",
                          f"와이파이 신호가 {mm.get('signal')}%로 매우 약한데, 같은 이름의 더 센 공유기"
                          f"(신호 {b['quality']}%, {b['band']})가 근처에 있습니다.", ["C02"], ["P24"], _P24_SAY)
        return result(PB, "와이파이 신호 약함", "C02", f"와이파이 신호가 {mm.get('signal')}%로 매우 약합니다.",
                      ["C02"], [], "공유기와 가까운 곳으로 옮기거나 벽·장애물을 줄여 주세요.", fixable=False)

    # ---------- C03 IP
    if P("C03"):
        c3 = m("C03")
        if c3.get("ipv4_off"):
            return result(PB, "IPv4가 꺼져 있음", "C03",
                          "와이파이 속성에서 '인터넷 프로토콜 버전 4(TCP/IPv4)'가 꺼져 있어 IP 주소를 받을 수 없습니다.",
                          ["C03"], ["P16"], "IPv4를 다시 켜면 주소를 받아 인터넷이 될 거예요.")
        if c3.get("duplicate"):
            return result(PB, "IP 주소 충돌", "C03", "같은 IP 주소를 쓰는 다른 기기가 있습니다.", ["C03"],
                          ["P03", "P04"] if c3.get("dhcp") is False else ["P03"],
                          "주소를 새로 받으면 충돌이 풀릴 거예요.")
        if c3.get("dhcp_service_stopped"):
            return result(PB, "주소를 받는 서비스가 꺼져 있음", "C03",
                          "IP 주소를 받아 오는 Windows 서비스(DHCP Client)가 꺼져 있습니다.", ["C03"], ["P15", "P03"],
                          "서비스를 켜고 주소를 다시 받아 올게요.")
        addr = m("C03").get("address")
        cause = (f"와이파이는 연결됐지만 공유기에서 IP 주소를 받지 못해 {addr} 임시 주소가 잡혔습니다."
                 if addr and str(addr).startswith("169.254.") else "와이파이는 연결됐지만 IP 주소가 없습니다.")
        return result(PB, "IP 주소를 받지 못함", "C03", cause, ["C03"], ["P03", "P06"],
                      "공유기에게 주소를 다시 받아오면 해결될 가능성이 높아요. 그래도 안 되면 와이파이를 다시 연결해볼게요.")

    # ---------- PC 경로 설정이 인터넷을 가로챔 (공유기는 응답하는데 바깥이 막힘)
    if (P("C04") or P("C05")) and m("C08").get("bad_routes"):
        r = m("C08")["bad_routes"][0]
        return result(PB, "잘못된 경로가 인터넷을 가로챔", "C08",
                      f"수동으로 추가된 경로({r['dest']} → {r['next_hop']})가 인터넷으로 가는 길을 막고 있습니다.",
                      ["C08"], ["P20"], "잘못된 경로를 지우면(백업 후) 원래 길로 인터넷이 될 거예요.")
    if P("C05") and "route_other" in c08_all:
        return result(PB, "다른 연결(VPN 등)이 인터넷 경로를 차지함", "C08", f["C08"].summary, ["C08"], [],
                      "VPN이나 가상 네트워크 프로그램을 끄거나 연결을 끊어 주세요.", fixable=False)

    # ---------- 조금 잃는 ping은 DNS 전부 실패를 설명하지 못한다 (실제 검증 F24: 와이파이 재연결 직후 손실 4%)
    def minor_loss(c):
        x = m(c)
        return bool(x.get("received")) and (x.get("loss_pct") or 0) < 20
    dns_dead = P("C06") and not m("C06").get("success") and not m("C06").get("dnscache_stopped")
    # 같은 순간 공용 DNS(대조 질의)는 답했다면 길은 열려 있다 → 손실이 커도 DNS 설정이 원인 (실제 검증 F24, 손실 34% 망)
    dns_only = dns_dead and m("C06").get("control_ok") is True
    skip_c04 = dns_dead and ((minor_loss("C04") and (minor_loss("C05") or st("C05") == "normal")) or dns_only)
    skip_c05 = dns_dead and (minor_loss("C05") or dns_only)

    # ---------- C04 게이트웨이 (공유기까지)
    if (P("C04") or W("C04")) and not skip_c04:
        status = Status.PROBLEM if P("C04") else Status.WARNING
        g = m("C04")
        manual = m("C03").get("dhcp") is False
        if manual and P("C04"):
            return result(PB, "잘못된 수동 IP 설정", "C03",
                          f"IP가 수동으로 설정돼 있고 지정된 게이트웨이 {g.get('target') or '없음'}가 응답하지 않습니다.",
                          ["C03", "C04"], ["P04"], "IP 설정을 자동으로 바꾸면 공유기가 올바른 주소를 알려줄 거예요.")
        if not g.get("target"):
            return result(PB, "게이트웨이 주소 없음", "C04", "IP는 있지만 공유기(게이트웨이) 주소를 받지 못했습니다.",
                          ["C03", "C04"], ["P03", "P06"], "주소를 다시 받아오면 공유기 주소도 함께 받아올 거예요.")
        if g.get("received") == 0:
            return result(PB, "공유기와 통신 안 됨", "C04",
                          "와이파이 연결과 IP는 정상인데 공유기가 전혀 응답하지 않습니다.", ["C04"], ["P06", "P07"],
                          "와이파이를 다시 연결하고, 그래도 안 되면 어댑터를 재시작해볼게요.")
        loss = g.get("loss_pct")
        band = m("C02").get("band")
        # 같은 이름의 더 센 공유기가 있으면 그쪽으로 옮기는 것이 가장 먼저 (몇 초 재연결, 설정은 안 바뀜)
        b = m("C02").get("better_bss")
        pre, near = (["P24"], f" 같은 이름의 더 센 공유기(신호 {b['quality']}%, {b['band']})도 근처에 있습니다.") if b else ([], "")
        cc = m("C02").get("channel_crowd") or {}
        if cc.get("level") == "busy":       # 무선 손실의 흔한 원인: 같은 채널을 쓰는 주변 공유기 (아파트·강의실)
            near += f" 지금 채널을 주변 공유기 {cc['strong']}대가 같이 씁니다."
        ev2 = ["C02", "C04"] if b else ["C04"]
        if band == "2.4GHz":
            # 같은 공유기의 5GHz 와이파이(다른 이름)가 저장돼 있으면 그쪽으로 옮기는 게 먼저 (P09는 같은 이름 안에서만 효과)
            rx = (["P25"] if m("C02").get("band_peer") else []) + ["P09", "P10"]
            bt = str(m("C02").get("bluetooth") or "").lower() == "on"
            why = (f"노트북과 공유기 사이에서 {loss:g}%의 손실이 생기고 있고, 혼잡한 2.4GHz 대역을 "
                   + ("블루투스와 함께 쓰고 있습니다." if bt else "쓰고 있습니다.")) + near
            return result(status, "무선 구간 패킷 손실", "C04", why, ["C02", "C04"], (pre + rx)[:3],
                          _P24_SAY if b else
                          "공유기까지 가는 무선 구간에서 데이터가 새고 있어요. 덜 붐비는 5GHz로 바꾸면 줄어들 가능성이 커요.")
        if W("C10"):
            return result(status, "무선 구간 패킷 손실", "C04",
                          f"공유기까지 {loss:g}% 손실이 있고 와이파이 절전이 켜져 있습니다." + near,
                          ev2 + ["C10"], (pre + ["P08", "P10"])[:3],
                          _P24_SAY if b else
                          "절전 기능이 무선 신호를 자주 쉬게 해서 손실이 생길 수 있어요. 절전을 끄면 나아질 거예요.")
        return result(status, "무선 구간 패킷 손실", "C04", f"노트북과 공유기 사이에서 {loss:g}% 손실이 생기고 있습니다." + near,
                      ev2, pre + ["P10"],
                      _P24_SAY if b else "무선 어댑터의 절전 동작(MIMO 절전)을 끄면 손실이 줄어들 수 있어요.")

    # ---------- 로그인이 필요한 와이파이 / 시계: 바깥 연결 실패를 설명하므로 C05보다 먼저
    c7 = m("C07")
    if c7.get("captive"):
        return result(PB, "와이파이 로그인이 필요함", "C07",
                      "이 와이파이는 로그인(약관 동의·계정 입력)을 해야 인터넷이 열리는 곳입니다.", ["C07"], ["P17"],
                      "로그인 페이지를 열어 드릴게요. 로그인한 뒤 다시 진단하세요.", fixable=True)
    if c7.get("clock_bad") and (P("C07") or c7.get("tls_fail")):
        return result(PB, "PC 시계가 틀려 보안 연결 실패", "C07",
                      f"PC 시계가 실제 시간과 달라 HTTPS 사이트의 인증서를 믿지 못하고 있습니다 ({f['C07'].summary}).",
                      ["C07"], ["P18"], "시간을 자동으로 맞추면 사이트가 다시 열릴 거예요.")

    # ---------- C05 공유기 너머
    if P("C05") and not skip_c05:
        e = m("C05")
        partial = e.get("received", 0) > 0
        if partial and st("C07") == Status.NORMAL and st("C06") != Status.PROBLEM:
            # 웹·주소 찾기는 정상인데 외부 ping만 일부 손실: 학교망 실제 PC 11/9에 6%·30%·38% (웹은 매번 정상).
            # 망이 ping을 덜 챙기는 경우가 흔해 '문제'로 보면 고칠 수 없는 문제로 오판하고 속도 재기도 건너뛰었음
            return result(Status.WARNING, "외부 ping 일부 손실 (웹은 정상)", "C05",
                          f"공유기 너머 8.8.8.8로 보낸 ping의 {e.get('loss_pct'):g}%가 응답이 없지만 웹 접속과 주소 찾기는 정상입니다.",
                          ["C05"], [],
                          "인터넷은 쓸 수 있어요. 학교·회사망은 ping을 덜 챙기는 경우가 많아 이 정도 손실은 흔해요. "
                          "영상 통화나 게임이 끊기면 '인터넷이 느려요'로 확인해 보세요.", fixable=False)
        return result(PB, "공유기 너머 구간 문제" if not partial else "공유기 너머 구간 패킷 손실", "C05",
                      "공유기까지는 정상인데 그 너머 인터넷으로 나가는 구간에서 "
                      + ("응답이 전혀 없습니다." if not partial else f"{e.get('loss_pct'):g}% 손실이 생깁니다."),
                      ["C05"], ["P13"],
                      "내 노트북이 아니라 공유기나 학교·통신사 쪽 문제라 PC 설정으로는 고칠 수 없어요.",
                      fixable=False)

    # ---------- C06 DNS
    if P("C06"):
        d = m("C06")
        servers = ", ".join(d.get("servers") or [])
        if d.get("dnscache_stopped"):
            return result(PB, "DNS 서비스가 꺼져 있음", "C06", "주소를 찾아 주는 Windows 서비스(DNS Client)가 꺼져 있습니다.",
                          ["C06"], ["P15"], "서비스를 다시 켤게요.")
        if d.get("mode") != "manual" and d.get("control_ok"):
            return result(PB, "받은 DNS 서버가 고장", "C06",
                          f"공유기·학교에서 받은 DNS 서버({servers})는 응답하지 않지만 공용 DNS({d.get('control_server')})는 됩니다.",
                          ["C06"], ["P19", "P13"],
                          "임시로 공용 DNS를 쓰면 바로 인터넷이 돼요. 망 관리자에게 알릴 신고서도 만들어 드릴게요.")
        if d.get("mode") == "manual":
            where = {"network": " (Windows 설정에서 이 와이파이에만 지정한 DNS)",
                     "unknown": " (공유기가 준 DNS와 다른 주소)"}.get(d.get("source") or "", "")
            # 서버에 직접 물어도 답이 없으니 DNS 기억 지우기(P02)로는 안 고쳐진다 → 바로 자동으로
            return result(PB, "DNS 설정 오류", "C06",
                          f"수동으로 설정된 DNS 서버({servers}){where}가 응답하지 않아 사이트 주소를 찾지 못합니다.",
                          ["C06"], ["P01"], "DNS를 자동(공유기가 주는 주소)으로 되돌리면 해결될 가능성이 높아요.")
        if m("C08").get("port_block_hit"):
            # AI 정밀 진단의 추가 검사(방화벽 규칙 자세히)로 확인된 사실 (11/11 시험 세트 H2)
            names = ", ".join(f"'{n}'" for n in m("C08")["port_block_hit"])
            return result(PB, "방화벽이 DNS(53번 포트)를 막음", "C08",
                          f"방화벽 규칙 {names}이 모든 프로그램의 53번 포트를 막아 DNS 서버({servers})에 물어볼 수 없습니다.",
                          ["C06", "C08"], ["P12"],
                          "보안 프로그램이나 관리 정책이 만든 규칙일 수 있어요. 어떤 규칙인지 안내할게요.")
        return result(PB, "DNS 서버 응답 없음", "C06", f"자동으로 받은 DNS 서버({servers})가 응답하지 않습니다.",
                      ["C06"], ["P02"], "주소 기억을 지우고 다시 시도해볼게요. 계속되면 공유기 DNS 문제일 수 있어요.")

    # ---------- C07 웹 / C08 PC 설정
    c08_kinds = m("C08").get("problem_kinds") or []
    if P("C07") or P("C08"):
        rx, titles = [], []
        for kinds, p, t in ((("proxy", "winhttp_proxy", "env_proxy"), "P05", "프록시 설정 오류"),
                            (("hosts",), "P11", "hosts 파일이 사이트를 막음"),
                            (("firewall",), "P12", "방화벽이 웹 연결을 막음")):
            if any(k in c08_kinds for k in kinds) and p not in rx:
                rx.append(p)
                titles.append(t)
        if rx:
            return result(PB, titles[0] if len(titles) == 1 else " + ".join(titles), "C08",
                          f"인터넷 연결은 정상인데 PC 설정이 웹 접속을 막고 있습니다: {f['C08'].summary}",
                          ["C08"], rx,
                          {"P05": "잘못된 프록시를 끄면 사이트가 다시 열릴 거예요.",
                           "P11": "hosts 파일의 문제 줄을 꺼 두면(삭제 아님) 사이트가 열릴 거예요.",
                           "P12": "방화벽 규칙이 브라우저를 막고 있어요. 보안 프로그램 규칙일 수 있어 직접 확인하도록 안내할게요."}[rx[0]])
        hit = m("C08").get("addr_block_hit")
        if hit and (P("C07") or W("C07")):
            # AI 정밀 진단의 추가 검사(사이트별 연결 + 방화벽 규칙 대조)로 확인된 사실 (실제 PC 11/8 F28)
            names = ", ".join(f"'{n}'" for n in hit)
            sites = ", ".join(m("C08").get("addr_block_sites") or []) or "일부 사이트"
            return result(PB, "방화벽이 일부 사이트 주소를 막음", "C08",
                          f"방화벽 규칙 {names}이 {sites}의 주소를 막고 있습니다. 다른 사이트는 정상입니다.",
                          ["C07", "C08"], ["P12"],
                          "보안 프로그램이나 자녀 보호 기능이 만든 규칙일 수 있어요. 어떤 규칙인지 안내할게요.")
        return result(PB, "웹 접속 실패 (원인 미확인)", "C07",
                      "인터넷과 DNS는 정상인데 웹 사이트 접속만 실패합니다.", ["C07"], ["P02", "P22"],
                      "주소 기억을 지워 보고, 그래도 안 되면 네트워크 설정 초기화(재부팅 필요)를 할 수 있어요.")

    # ---------- 추가 검사가 찾은, 일부 사이트 주소를 막는 방화벽 규칙 (기본 검사의 웹 접속은 정상: 네이버·구글만 봄)
    if m("C08").get("addr_block_hit"):
        names = ", ".join(f"'{n}'" for n in m("C08")["addr_block_hit"])
        sites = ", ".join(m("C08").get("addr_block_sites") or []) or "일부 사이트"
        return result(Status.WARNING, "방화벽이 일부 사이트 주소를 막음", "C08",
                      f"방화벽 규칙 {names}이 {sites}의 주소를 막고 있습니다. 다른 사이트는 정상입니다.",
                      ["C08"], ["P12"], "보안 프로그램이나 자녀 보호 기능이 만든 규칙일 수 있어요. 어떤 규칙인지 안내할게요.")

    # ---------- 고칠 수 있는 설정 이상 (끊김 기록보다 먼저: 기록은 과거, 설정은 지금의 원인)
    if m("C08").get("bad_routes"):
        r = m("C08")["bad_routes"][0]
        return result(Status.WARNING, "인터넷 길을 바꾸는 수동 경로", "C08",
                      f"수동으로 추가된 경로({r['dest']} → {r['next_hop']})가 인터넷으로 가는 길을 다른 곳으로 돌리고 있습니다.",
                      ["C08"], ["P20"], "지금은 접속되더라도 느려지거나 끊길 수 있어요. 백업 후 이 경로를 지우면 원래 길로 돌아가요.")
    if W("C03") and m("C03").get("dhcp_service_stopped"):
        return result(Status.WARNING, "주소를 받는 서비스가 꺼져 있음", "C03",
                      "DHCP Client 서비스가 꺼져 있어 지금 주소의 사용 기간이 끝나면 인터넷이 끊깁니다.", ["C03"], ["P15"],
                      "서비스를 다시 켜 둘게요.")
    if W("C03") and m("C03").get("mtu_nondefault"):
        return result(Status.WARNING, "MTU가 기본값과 다름", "C03", f["C03"].summary, ["C03"], ["P21"],
                      "한 번에 보내는 데이터 크기(MTU)가 바뀌어 있으면 일부 사이트가 느리거나 안 열릴 수 있어요.")
    if W("C07") and c7.get("clock_bad"):
        return result(Status.WARNING, "PC 시계가 틀림", "C07", f["C07"].summary, ["C07"], ["P18"],
                      "지금은 되지만 보안 사이트가 곧 안 열릴 수 있어요. 시간을 자동으로 맞출게요.")

    # ---------- 간헐적 끊김
    if P("C09") or W("C09"):
        d = m("C09")
        if W("C10"):
            return result(Status.WARNING, "절전 후 반복되는 끊김", "C10",
                          "지금 연결은 정상이지만, 와이파이 절전 기능 때문에 연결이 자주 끊기고 있습니다.",
                          ["C09", "C10"], ["P08"], "지금 당장은 문제없지만 자주 끊기는 원인이 보여요. 와이파이 절전을 끄면 끊김이 줄어들 거예요.")
        return result(Status.WARNING, "잦은 끊김", "C09",
                      f"최근 {d.get('days')}일 동안 비정상 끊김·연결 실패가 {d.get('abnormal')}회 있었습니다.",
                      ["C09"], [], "지금 연결은 정상이에요. 끊김 직전 기록을 정밀 분석해야 원인을 알 수 있어요.", fixable=False)
    if W("C10"):
        return result(Status.WARNING, "와이파이 절전 켜짐", "C10",
                      "와이파이 절전이 강하게 켜져 있어 신호가 자주 쉬거나 끊길 수 있습니다.", ["C10"], ["P08"],
                      "지금은 연결이 정상이지만, 절전을 끄면 속도 저하나 끊김을 예방할 수 있어요.")

    # ---------- 그 밖의 주의
    if W("C02"):
        mm = m("C02")
        b = mm.get("better_bss")
        rx = (["P24"] if b else []) + (["P25"] if mm.get("band_peer") else []) + (["P09"] if mm.get("band") == "2.4GHz" else [])
        cause = f"와이파이 신호가 {mm.get('signal')}%로 다소 약합니다."
        if b:
            cause += f" 같은 이름의 더 센 공유기(신호 {b['quality']}%, {b['band']})가 근처에 있습니다."
        return result(Status.WARNING, "와이파이 신호 보통", "C02", cause, ["C02"], rx,
                      _P24_SAY if b else "지금은 쓸 수 있지만 공유기에서 멀어지면 끊길 수 있어요.")
    if W("C05"):
        return result(Status.WARNING, "일부 외부 주소만 응답 없음", "C05", f["C05"].summary, ["C05"], [],
                      "인터넷은 되지만 이 망에서 일부 주소를 막고 있는 것 같아요.", fixable=False)
    if W("C06"):
        return result(Status.WARNING, "DNS 응답 불안정", "C06", f["C06"].summary, ["C06"], ["P02"],
                      "주소 찾기가 느리거나 가끔 실패해요. 주소 기억을 지우면 나아질 수 있어요.")
    if W("C08"):
        return result(Status.WARNING, "확인이 필요한 설정", "C08", f["C08"].summary, ["C08"], [],
                      "지금 접속은 되지만 평소와 다른 설정이 있어요. 직접 만든 설정인지 확인해 주세요.", fixable=False)
    if W("C03"):
        return result(Status.WARNING, "수동 IP 사용 중", "C03", f["C03"].summary, ["C03"], [],
                      "지금은 정상이지만 다른 와이파이로 옮기면 연결이 안 될 수 있어요.", fixable=False)

    return {"status": "정상", "title": "이상 없음", "root_cause_check": "", "cause": "모든 검사가 정상입니다.",
            "evidence": [], "consequences": [], "fixable": True, "prescriptions": [],
            "explain": "네트워크에서 문제를 찾지 못했어요.", "source": "rule", "sure": True}
