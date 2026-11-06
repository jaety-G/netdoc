# 넷닥 실제 고장 검증 2026-11-06T07:54:14

PC: Windows 10.0.26300.0, AI: 사용, 처방 적용: 예

시작 전 상태: C09 problem

| 고장 | 기대 | 규칙 원인 | AI 원인 | 규칙 처방 | AI 처방 | 적용 결과 | 처방 후 | 진단 시간 | 복구 |
|---|---|---|---|---|---|---|---|---|---|
| F10 정상 | 없음  | C09 X | - O | - O |  O | - | - | 62초 | O 17초 |
| F01 DNS 1.2.3.4 | C06 P01 | C06 O | C06 O | P02 P01 O | P02 X | P02 효과 없음 | DNS 설정 오류 | 67초 | O 16초 |
| F03 없는 프록시 | C08 P05 | C08 O | C08 O | P05 O | P05 O | P05 해결됨 | 잦은 끊김 | 53초 | O 15초 |
| F04 hosts naver.com 고정 | C08 P11 | C08 O | C08 O | P11 O | P11 O | P11 해결됨 | 잦은 끊김 | 50초 | O 15초 |
| F06 방화벽 브라우저 차단 | C08 P12 | C08 O | C08 O | P12 O | P12 O | P12 안내 | 방화벽이 웹 연결을 막음 | 46초 | O 17초 |
| F08 와이파이 최대 절전 | C10 P08 | C10 O | C10 O | P08 O | P08 O | P08 해결됨 | 잦은 끊김 | 50초 | O 15초 |
| F18 WinHTTP 프록시 | C08 P05 | C08 O | C08 O | P05 O | P05 O | P05 해결됨 | 잦은 끊김 | 48초 | O 15초 |
| F23 환경 변수 프록시 | C08 P05 | C08 O | C08 O | P05 O | P05 O | P05 해결됨 | 잦은 끊김 | 48초 | O 15초 |
| F20 MTU 1280 | C03 P21 | C09 X | C03 O | - X | P21 O | P21 해결됨 | 잦은 끊김 | 50초 | O 15초 |
| F13 DHCP 클라이언트 서비스 꺼짐 | | 오류: RuntimeError: 고장 만들기 실패: Stop-Service : ���� ������ ���� 'DH | | | | | | | X |
| F16 PC 시계 400일 빠름 | C07 P18 | C02 X | C02 X | P15 P06 X | P15 X | P15 켜짐 | PC 시계가 틀림 | 68초 | O 17초 |
| F14 어댑터 속성에서 IPv4 끔 | C03 P16 | C03 O | C03 O | P16 O | P16 P03 O | P16 켜짐, P03 해결됨 | 잦은 끊김 | 70초 | O 17초 |
| F19 수동 경로가 인터넷 가로챔 | C08 P20 | C09 X | C08 O | - X | P20 O | P20 해결됨 | 잦은 끊김 | 61초 | O 16초 |
| F22 방화벽 기본 차단 | C08 P23 | C08 O | C08 O | P23 O | P23 O | P23 해결됨 | 잦은 끊김 | 55초 | O 17초 |
| F02 잘못된 게이트웨이(수동 IP) | C03 P04 | C03 O | C03 O | P04 O | P04 P06 O | P04 해결됨, P06 적용 안 함 | 잦은 끊김 | 66초 | O 17초 |
| F12 WLAN 서비스 꺼짐 | C02 P15 | C02 O | C02 O | P15 P06 O | P07 P15 O | P07 효과 없음, P15 켜짐 | 잦은 끊김 | 57초 | O 16초 |
| F11 비행기 모드·와이파이 끔 | C02 P14 | C02 O | C02 O | P14 P06 O | P14 P07 O | P14 켜짐, P07 켜짐 | 잦은 끊김 | 51초 | O 15초 |
| F21 자동 연결 끄고 연결 끊기 | C02 P06 | C09 X | C06 X | - X |  X | - | - | 49초 | O 17초 |
| F15 장치 관리자에서 와이파이 끔 | C01 P07 | C01 O | C01 O | P07 O | P07 O | P07 켜짐 | 잦은 끊김 | 51초 | O 16초 |
| F05 어댑터 꺼짐 | C01 P07 | C01 O | C01 O | P07 O | P07 O | P07 켜짐 | 잦은 끊김 | 34초 | O 25초 |

- 원인 정확도: 규칙 14/19, AI 17/19
- 처방 정확도: 규칙 15/19, AI 16/19
- 수리 성공: 13/17 (설정으로 고치는 고장 기준)
- 오탐(F10에서 '문제'): 0

## 오류
- F13: RuntimeError: 고장 만들기 실패: Stop-Service : ���� ������ ���� 'DHCP Client (Dhcp)' ���񽺸� ������ �� �����ϴ�. '.' ��ǻ���� WinHttpAutoProxySvc ����
���� �� �� �����ϴ�.
��ġ C:\netdoc\eval\faults\fault.ps1:246 ����:13
+             Stop-Service -Name Dhcp -Force
+             ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    + CategoryInfo          : CloseError: (System.ServiceProcess.ServiceController:ServiceController) [Stop-Service],  
   ServiceCommandException
    + FullyQualifiedErrorId : CouldNotStopService,Microsoft.PowerShell.Commands.StopServiceCommand
