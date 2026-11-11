"""처방 카탈로그 P01~P25 (설계 문서 5-1).

AI와 규칙은 여기 있는 ID만 고를 수 있다. 실제 적용 코드(백업·확인·롤백)는 3단계에서 붙인다.
targets: 이 처방이 고치는 검사. 대상 검사가 전부 정상이면 '정상인 검사를 고치는 처방'으로 보고 뺀다.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class Rx:
    id: str
    name: str
    cause: str            # 대상 원인
    admin: bool           # 관리자 권한 필요
    backup: str           # 백업 대상 ('' = 없음)
    verify: str           # 적용 후 확인
    targets: tuple        # 관련 검사
    kind: str = "change"  # change(설정 변경) / guide(안내만) / report(신고서)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["targets"] = list(self.targets)
        return d


CATALOG: dict[str, Rx] = {r.id: r for r in [
    Rx("P01", "DNS 자동으로", "DNS 수동 설정 오류", True, "기존 DNS", "DNS 조회 성공", ("C06",)),
    Rx("P02", "DNS 기억 지우기", "잘못된 주소 기억", False, "", "DNS 조회 성공", ("C06", "C07")),
    Rx("P03", "IP 다시 받기", "IP 못 받음", True, "", "정상 IP", ("C03", "C04")),
    Rx("P04", "수동 IP를 자동으로", "잘못된 IP·게이트웨이", True, "기존 IP 설정", "게이트웨이 ping", ("C03", "C04")),
    Rx("P05", "프록시 끄기", "잘못된 프록시 (브라우저·WinHTTP·환경 변수)", True, "프록시 설정 전체", "웹 접속",
       ("C07", "C08")),
    Rx("P06", "와이파이 재연결", "연결 끊김·자동 연결 꺼짐", False, "", "게이트웨이 ping", ("C02", "C03", "C04")),
    Rx("P07", "어댑터 켜기·재시작", "어댑터 꺼짐·드라이버 멈춤", True, "", "연결·ping", ("C01", "C02", "C03", "C04")),
    Rx("P08", "와이파이 절전 끄기", "절전으로 끊김·손실", True, "기존 절전 설정", "설정값", ("C04", "C09", "C10")),
    Rx("P09", "5GHz 우선", "2.4GHz 혼잡·블루투스 충돌", True, "기존 대역 설정", "손실률 재측정", ("C02", "C04", "C05")),
    Rx("P10", "MIMO 절전 끄기", "무선 손실", True, "기존 값", "손실률 재측정", ("C04", "C05")),
    Rx("P11", "hosts 문제 줄 비활성화", "잘못된 주소 고정", True, "hosts 전체", "사이트 접속", ("C07", "C08")),
    Rx("P12", "방화벽 차단 안내", "차단 규칙", False, "", "안내만 (보안 프로그램 규칙일 수 있어 자동 삭제 안 함)",
       ("C07", "C08"), "guide"),
    Rx("P13", "학교·통신사 신고서 작성", "학교·통신사 구간 문제", False, "", "설정 변경 없음", ("C05", "C06", "C07"),
       "report"),
    Rx("P14", "와이파이 켜기", "비행기 모드·와이파이 꺼짐", False, "", "무선 켜짐", ("C02",)),
    Rx("P15", "네트워크 서비스 켜기", "WLAN·DHCP·DNS 서비스 꺼짐", True, "서비스 시작 유형", "서비스 실행",
       ("C02", "C03", "C06")),
    Rx("P16", "IPv4 다시 켜기", "어댑터 속성에서 IPv4 꺼짐", True, "기존 상태", "IP 받기", ("C03",)),
    Rx("P17", "와이파이 로그인 페이지 열기", "로그인이 필요한 와이파이(캡티브 포털)", False, "", "안내만", ("C05", "C07"),
       "guide"),
    Rx("P18", "시간 자동으로 맞추기", "PC 시계 틀림 → HTTPS 실패", True, "", "보안 연결", ("C07",)),
    Rx("P19", "공용 DNS로 임시 변경", "받은 DNS 서버 고장 (공용 DNS는 됨)", True, "기존 DNS", "DNS 조회 성공",
       ("C06", "C07")),
    Rx("P20", "잘못된 경로 지우기", "수동 경로가 인터넷을 가로챔", True, "지울 경로", "외부 연결", ("C04", "C05", "C08")),
    Rx("P21", "MTU 기본값으로", "MTU가 기본값(1500)과 다름", True, "기존 MTU", "설정값", ("C03", "C04", "C05")),
    Rx("P22", "네트워크 설정 초기화", "원인을 못 찾은 연결 문제 (Winsock·TCP/IP 손상)", True, "",
       "재부팅 후 적용, 되돌릴 수 없음", ("C05", "C06", "C07"), "reset"),
    Rx("P23", "방화벽 기본 차단 풀기", "방화벽이 모든 나가는 연결을 기본 차단", True, "방화벽 프로필 설정", "외부 연결",
       ("C04", "C05", "C06", "C07", "C08")),
    Rx("P24", "더 좋은 공유기로 옮기기", "같은 이름 와이파이의 더 센 공유기(BSSID)를 두고 먼 공유기에 붙어 있음", False,
       "지금 공유기(BSSID)", "신호·공유기 ping", ("C02", "C04")),
    Rx("P25", "같은 공유기의 5GHz 와이파이로", "공유기가 2.4GHz·5GHz를 다른 이름으로 내보내는데 2.4GHz에 붙어 있음", False,
       "지금 와이파이·공유기", "대역·신호·공유기 ping", ("C02", "C04")),
]}

ENABLERS = {"P07", "P14", "P15", "P16"}   # 켜기만 하는 처방: 성공해도 다음 처방(예: 재연결)을 이어서 한다


def get(rx_id: str) -> Rx | None:
    return CATALOG.get(rx_id)


def applicable(rx_id: str, findings: dict) -> tuple[bool, str]:
    """이 PC 상태에서 처방이 의미가 있는가. findings: {검사 ID: Finding}.
    AI가 고른 처방도, 사용자가 적용을 누른 처방도 이 검사를 거친다."""
    def m(cid: str) -> dict:
        f = findings.get(cid)
        return f.metrics if f is not None else {}

    def st(cid: str) -> str:
        f = findings.get(cid)
        return f.status.value if f is not None else ""

    c08_kinds = {i.get("kind") for i in m("C08").get("issues", [])}
    c02, c03, c06, c07 = m("C02"), m("C03"), m("C06"), m("C07")
    if rx_id == "P14" and not c02.get("radio_off"):
        return False, "와이파이 무선이 꺼져 있지 않음"
    if rx_id == "P15" and not (c02.get("wlansvc_stopped") or c03.get("dhcp_service_stopped") or c06.get("dnscache_stopped")):
        return False, "꺼진 네트워크 서비스가 없음"
    if rx_id == "P16" and not c03.get("ipv4_off"):
        return False, "IPv4가 켜져 있음"
    if rx_id == "P17" and not c07.get("captive"):
        return False, "로그인 페이지가 감지되지 않음"
    if rx_id == "P18" and not c07.get("clock_bad"):
        return False, "PC 시계가 정상"
    if rx_id == "P22" and not any(st(c) == "problem" for c in ("C03", "C04", "C05", "C06", "C07")):
        return False, "IP·연결·DNS·웹 검사에 '문제'가 없어 전체 초기화할 이유가 없음"
    if rx_id == "P19" and not (st("C06") == "problem" and c06.get("control_ok")):
        return False, "공용 DNS로 바꿔도 나아진다는 근거가 없음"
    if rx_id == "P20" and not m("C08").get("bad_routes"):
        return False, "지울 수동 경로가 없음"
    if rx_id == "P21" and not c03.get("mtu_nondefault"):
        return False, "MTU가 기본값"
    if rx_id == "P24" and not (c02.get("connected") and c02.get("better_bss")):
        return False, "같은 이름의 와이파이 중 지금보다 확실히 나은 공유기가 없음"
    if rx_id == "P25" and not (c02.get("connected") and c02.get("band_peer")):
        return False, "같은 공유기의 5GHz 와이파이가 저장돼 있지 않거나 신호가 약함"
    if rx_id == "P23" and "firewall_default" not in c08_kinds:
        return False, "방화벽 기본 차단이 아님"
    if rx_id == "P06" and c02.get("connected") and st("C04") == "normal":
        return False, "이미 와이파이에 연결되어 있음"
    if rx_id == "P01" and m("C06").get("mode") != "manual":
        return False, "DNS가 이미 자동 설정이라 바꿀 것이 없음"
    if rx_id == "P04" and m("C03").get("dhcp") is not False:
        return False, "IP가 이미 자동 설정이라 바꿀 것이 없음"
    if rx_id == "P05" and not m("C08").get("proxy_enabled") and not c08_kinds & {"proxy", "winhttp_proxy", "env_proxy"}:
        return False, "프록시가 꺼져 있음"
    if rx_id == "P06" and m("C01").get("enabled") is False:
        return False, "와이파이 어댑터가 꺼져 있어 재연결할 수 없음 (어댑터를 먼저 켜야 함)"
    if rx_id == "P06" and str(m("C02").get("wifi_radio") or "").lower() in ("off", "disabled"):
        return False, "와이파이 자체가 꺼져 있어 재연결할 수 없음"
    if rx_id == "P06" and not (m("C02").get("profile") or m("C02").get("ssid")) and st("C02") != "problem":
        return False, "다시 연결할 와이파이 이름을 모름"
    if rx_id == "P08" and st("C10") == "normal":
        return False, "와이파이 절전이 이미 꺼져 있음"
    if rx_id == "P09" and m("C02").get("band") not in ("2.4GHz", None):
        return False, f"이미 {m('C02').get('band')} 대역 사용 중"
    if rx_id == "P11" and "hosts" not in c08_kinds:
        return False, "hosts 파일에 문제 줄이 없음"
    if rx_id == "P06" and c02.get("wlansvc_stopped"):
        return False, "WLAN 서비스가 꺼져 있어 재연결할 수 없음 (서비스를 먼저 켜야 함)"
    if rx_id == "P07" and st("C01") == "normal":
        return False, "와이파이 어댑터가 정상이라 켜거나 다시 시작할 필요가 없음"
    if rx_id == "P12" and not (c08_kinds & {"firewall", "firewall_ping"} or m("C08").get("addr_block_hit")
                               or m("C08").get("port_block_hit")):
        return False, "차단하는 방화벽 규칙이 없음"
    return True, ""
