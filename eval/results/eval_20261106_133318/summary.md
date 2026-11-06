# 넷닥 실제 고장 검증 2026-11-06T13:34:33

PC: Windows 10.0.26300.0, AI: 사용, 처방 적용: 예

시작 전 상태: C06 warning, C09 problem

| 고장 | 기대 | 규칙 원인 | AI 원인 | 규칙 처방 | AI 처방 | 적용 결과 | 처방 후 | 진단 시간 | 복구 |
|---|---|---|---|---|---|---|---|---|---|
| F10 정상 | 없음  | C09 X | C06 X | - O |  O | - | - | 128초 | O 18초 |
| F01 DNS 1.2.3.4 | C06 P01 | C06 O | C06 O | P01 O | P01 P19 O | P01 해결됨, P19 적용 안 함 | 잦은 끊김 | 64초 | O 17초 |
| F24 설정 앱에서 이 와이파이만 DNS 수동 192.193.194.195 | C06 P01 | C06 O | C06 O | P01 O | P19 X | P19 해결됨, P01 적용 안 함 | 잦은 끊김 | 56초 | O 20초 |
| F03 없는 프록시 | C08 P05 | C08 O | C08 O | P05 O | P05 O | P05 해결됨 | 잦은 끊김 | 62초 | O 20초 |
| F04 hosts naver.com 고정 | C08 P11 | C08 O | C08 O | P11 O | P11 P02 O | P11 해결됨, P02 적용 안 함 | 잦은 끊김 | 58초 | O 19초 |
| F06 방화벽 브라우저 차단 | C08 P12 | C08 O | C08 O | P12 O | P12 O | P12 안내 | 방화벽이 웹 연결을 막음 | 51초 | O 19초 |
| F08 와이파이 최대 절전 | C10 P08 | C10 O | C06 X | P08 O | P08 O | P08 해결됨 | 잦은 끊김 | 55초 | O 20초 |
| F18 WinHTTP 프록시 | C08 P05 | C08 O | C08 O | P05 O | P05 P22 O | P05 해결됨, P22 적용 안 함 | 잦은 끊김 | 59초 | O 20초 |
| F23 환경 변수 프록시 | C08 P05 | C08 O | C08 O | P05 O | P05 P22 O | P05 해결됨, P22 적용 안 함 | 잦은 끊김 | 59초 | O 19초 |
| F20 MTU 1280 | C03 P21 | C03 O | C06 X | P21 O | P21 O | P21 해결됨 | 잦은 끊김 | 56초 | O 20초 |
| F13 DHCP 클라이언트 서비스 꺼짐 | | 건너뜀: 이 PC에서 만들 수 없음 | | | | | | | - |
| F16 PC 시계 400일 빠름 | C07 P18 | C07 O | C07 O | P18 O | P18 O | P18 해결됨 | 잦은 끊김 | 61초 | O 17초 |
| F14 어댑터 속성에서 IPv4 끔 | C03 P16 | C03 O | C03 O | P16 O | P16 P03 O | P16 켜짐, P03 해결됨 | 잦은 끊김 | 45초 | O 16초 |
| F19 수동 경로가 인터넷 가로챔 | C08 P20 | C08 O | C06 X | P20 O | P20 O | P20 실패 | 와이파이 연결 안 됨 | 2427초 | X 130초 |
| F22 방화벽 기본 차단 | C08 P23 | C08 O | C08 O | P23 O | P23 P06 O | P23 되돌림, P06 효과 없음 | 방화벽이 모든 나가는 연결을 막음 | 55초 | X 131초 |
| F02 잘못된 게이트웨이(수동 IP) | | 오류: RuntimeError: 고장 만들기 실패: Get-NetRoute : CIM ���� ���� ROOT/S | | | | | | | O |
| F12 WLAN 서비스 꺼짐 | C02 P15 | C02 O | C02 O | P15 P06 O | P15 O | P15 켜짐, P06 해결됨 | 잦은 끊김 | 60초 | O 20초 |
| F11 비행기 모드·와이파이 끔 | C02 P14 | C02 O | C02 O | P14 P06 O | P14 O | P14 켜짐, P06 해결됨 | 잦은 끊김 | 56초 | O 21초 |
| F21 자동 연결 끄고 연결 끊기 | C02 P06 | C02 O | C02 O | P06 O |  X | P06 해결됨 | 잦은 끊김 | 56초 | O 21초 |
| F15 장치 관리자에서 와이파이 끔 | C01 P07 | C01 O | C01 O | P07 O | P07 O | P07 켜짐 | 잦은 끊김 | 52초 | O 21초 |
| F05 어댑터 꺼짐 | C01 P07 | C01 O | C01 O | P07 O | P07 O | P07 켜짐 | 잦은 끊김 | 50초 | O 20초 |

- 원인 정확도: 규칙 18/19, AI 15/19
- 처방 정확도: 규칙 19/19, AI 17/19
- 수리 성공: 15/17 (설정으로 고치는 고장 기준)
- 오탐(F10에서 '문제'): 0

## 오류
- F02: RuntimeError: 고장 만들기 실패: Get-NetRoute : CIM ���� ���� ROOT/StandardCimv2/MSFT_NetRoute Ŭ������ �ν��Ͻ��� ���� CIM ����: SELECT * FROM MSFT_Net
Route  WHERE ((DestinationPrefix LIKE '0.0.0.0/0')) AND ((InterfaceIndex = 12))���� ��ġ�ϴ� MSFT_NetRoute ��ü�� ã�� 
���߽��ϴ�. ���� �Ű� ������ �����ϰ� �ٽ� �õ��Ͻʽÿ�.
��ġ C:\netdoc\eval\faults\fault.ps1:145 ����:20
+ ...      $gw = (Get-NetRoute -InterfaceIndex $a.ifIndex -DestinationPrefi ...
+                 ~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
    + CategoryInfo          : ObjectNotFound: (MSFT_NetRoute:String) [Get-NetRoute], CimJobException
    + FullyQualifiedErrorId : CmdletizationQuery_NotFound,Get-NetRoute
