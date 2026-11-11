"""판정 기준과 검사 대상 (설계 문서 4-1의 초기값, 검증 실험으로 조정)."""

# --- ping (C04 게이트웨이, C05 외부) ---
PING_COUNT = 50
PING_INTERVAL_MS = 200        # 50회 x 0.2초 = 약 10초 (ping.exe 기본 1초 간격이면 50초)
PING_TIMEOUT_MS = 1000
PING_EARLY_STOP = 10          # 처음 10회가 전부 실패하면 손실 100%로 보고 중단
LOSS_NORMAL_MAX = 1.0         # 손실 1% 이하 정상
LOSS_WARN_MAX = 3.0           # 1~3% 주의, 3% 초과 문제

EXTERNAL_TARGET = "8.8.8.8"
EXTERNAL_FALLBACK = "1.1.1.1"  # 8.8.8.8만 막힌 망 구분용
FALLBACK_COUNT = 10

# --- C02 와이파이 신호 ---
SIGNAL_NORMAL_MIN = 70        # 70% 이상 정상
SIGNAL_WARN_MIN = 40          # 40~69% 주의, 40% 미만 문제
# 같은 이름 와이파이의 더 좋은 공유기(BSSID) 찾기 (P24)
BSS_MIN_QUALITY = 60          # 옮겨 갈 공유기 신호가 60% 이상이어야 후보
BSS_MIN_GAIN = 15             # 점수가 15 이상 높아야 옮긴다 (조금 나은 정도로는 끊김만 생김)
BSS_BAND_BONUS = 10           # 5·6GHz는 같은 신호라도 빠르므로 10점 가산 (신호 50% 이상일 때만)
# 같은 공유기가 이름을 나눠 내보내는 5GHz 와이파이 (P25, 예: SK_xxxx_2.4G → SK_xxxx_5G)
PEER_MIN_QUALITY = 55         # 5GHz 쪽 신호가 이 이상이고
PEER_MAX_DROP = 20            # 지금(2.4GHz)보다 20 넘게 약하지 않을 때만 후보 (5GHz는 벽에 약함)
PEER_MAC_GAP = 16             # 공유기 주소 끝자리 차이가 이 안이면 같은 공유기로 봄
# 채널 혼잡: 지금 채널(2.4GHz는 겹치는 ±4채널, 5·6GHz는 같은 80MHz 묶음)을 같이 쓰는 다른 공유기
CROWD_MIN_QUALITY = 40        # 신호 40% 이상이어야 '같이 쓰는' 공유기로 셈 (약한 것은 거의 방해하지 않음)
CROWD_BUSY = 3                # 이만큼 있으면 붐빔
CROWD_BETTER_BY = 2           # 다른 채널이 이만큼 덜 붐비면 바꾸라고 권함
CROWD_MIN_SEEN = 5            # 새로 스캔하지 않은 목록이 이보다 짧으면 혼잡을 판단하지 않음

# --- C06 DNS ---
DNS_NAMES = ["naver.com", "google.com", "anyang.ac.kr"]
DNS_MAX_SERVERS = 2
DNS_CONTROL = "1.1.1.1"       # 대조용 공용 DNS: 내 DNS만 죽었는지, DNS 자체가 막혔는지 구분
DNS_CONTROL_ALT = "8.8.8.8"
CLOCK_SKEW_SEC = 300          # PC 시계가 5분 넘게 틀리면 HTTPS 인증서 확인이 실패할 수 있음
DNS_FAST_MS = 100             # 100ms 이하 정상

# --- C07 웹 접속 (시스템 프록시를 거치는 실제 HTTPS 요청) ---
WEB_URLS = ["https://www.naver.com/", "https://www.google.com/"]
WEB_TIMEOUT_SEC = 6

# --- C08 이상 설정 ---
# hosts에서 이 도메인을 고정해 두면 '접속 차단 항목'(문제)로 본다
WATCH_DOMAINS = DNS_NAMES + ["daum.net", "youtube.com", "microsoft.com", "windowsupdate.com"]
# 개발 도구가 자동으로 넣는 hosts 항목은 낯선 항목으로 세지 않는다
HOSTS_KNOWN_NAMES = {
    "localhost", "localhost.localdomain", "host.docker.internal",
    "gateway.docker.internal", "kubernetes.docker.internal",
}
BROWSER_EXES = {
    "chrome.exe", "msedge.exe", "firefox.exe", "whale.exe", "iexplore.exe",
    "opera.exe", "brave.exe",
}

# --- C09 끊김 기록 ---
LOG_DAYS = 3
DROPS_WARN = 5                # 비정상 끊김·연결 실패 5~9회 주의
DROPS_PROBLEM = 10            # 10회 이상 문제
POWER_NEAR_SEC = 120          # 절전·종료 이벤트 전후 2분 안의 끊김은 정상 끊김
RESUME_AFTER_SEC = 180        # 절전 해제 후 3분 안의 끊김은 '절전 해제 직후'로 표시
ROAM_SEC = 60                 # 60초 안에 다른 SSID로 붙으면 이동(정상)
FAIL_DEDUPE_SEC = 60          # 같은 SSID 연결 실패가 60초 안에 반복되면 1회로

# --- C10 절전 ---
# 전원 옵션 '무선 어댑터 설정 > 절전 모드' 값: 0 최대 성능, 1 저전력, 2 중간 절전, 3 최대 절전
# Windows 기본값은 전원 연결 0, 배터리 2 이므로 그보다 강한 절전만 '켜짐'으로 본다
POWER_SAVE_WARN = {"ac": 1, "dc": 3}
POWER_LEVEL_KO = {0: "최대 성능", 1: "저전력", 2: "중간 절전", 3: "최대 절전"}

# --- 실행 ---
MAX_WORKERS = 8
