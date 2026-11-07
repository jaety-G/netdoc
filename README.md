# 넷닥 (NetDoc)

버튼 하나로 AI가 내 PC 네트워크를 진단하고, 원인에 맞는 처방까지 직접 적용해주는 오프라인 네트워크 닥터.

> 현재(2026-11-07): 검사 실행기, 화면 + AI 진단, 처방 엔진(P01~P24), 실행 파일(NetDoc.exe), 실제 고장 검증 도구(F01~F25) 완료. 다음: 정밀 진단(4단계), 본 실험.

## 팀원이라면

- 처음 받기·매일 작업 흐름·코드 규칙: [`CONTRIBUTING.md`](CONTRIBUTING.md)
- 목적과 목표: [`docs/목적과_목표.md`](docs/목적과_목표.md) / 검증 결과: [`docs/검증_기록.md`](docs/검증_기록.md) / 할 일: [`docs/해야할_일.md`](docs/해야할_일.md)
- 네트워크가 고장 나는 경우 45가지: [`docs/고장_목록.md`](docs/고장_목록.md)

## 설치 없이 실행 (NetDoc.exe)

1. `NetDoc.exe`를 아무 폴더에 두고 더블클릭 → 관리자 권한 허용 → 브라우저에 화면이 열린다
2. 검은 창(서버)을 닫으면 넷닥이 꺼진다. 두 번 실행하면 이미 켜진 화면을 다시 연다
3. 기록은 exe 옆 `NetDoc_data` 폴더 (`netdoc.db`, `runs\`)
4. AI 진단을 쓰려면 Ollama와 netdoc 모델이 있어야 한다 (`ollama create netdoc -f ai\Modelfile`). 없으면 규칙 판정만으로 동작

```bat
NetDoc.exe                    :: 화면
NetDoc.exe check --sim all    :: 명령줄 검사
NetDoc.exe selftest           :: 묶인 파일·기록 폴더·판정 코드 점검
```

### exe 만들기

Python 3.12가 있는 Windows PC에서 `build.bat` 더블클릭 → 패키지 설치 → 테스트 → `dist\NetDoc.exe` 생성 → 자체 점검.
설정은 `netdoc.spec` (한 파일, 관리자 권한 매니페스트, 아이콘·파일 정보 포함).

## 처방

진단 결과 카드에서 처방을 고르고 [처방 적용하기] → 바뀌는 내용 확인 → [적용].

처방마다: **백업 → 적용 → 즉시 확인 검사 → 효과 없으면 백업값으로 되돌림**, 모두 끝나면 **기본 검사 10개 재실행 → 전후 비교**.

- 진단이 제안한 처방만 적용 가능 (서버가 확인). 사용자가 체크한 것이 승인이며, 감사 기록에 승인 여부와 처방을 고른 주체(AI/규칙)가 남는다
- 진단이 정한 순서대로 적용하고, 한 처방으로 해결되면 남은 설정 변경은 하지 않는다. 켜기 처방(P07·P14·P15·P16)은 켠 뒤 다음 처방으로 이어간다
- 이 PC 상태에서 의미 없는 처방은 건너뛴다 (예: DNS가 이미 자동인데 P01, 어댑터가 정상인데 P07). AI가 고른 처방도 같은 검사를 거친다
- 안내(P12·P17)·신고서(P13)만 고른 경우 설정이 바뀌지 않아 다시 진단하지 않는다. P22는 재부팅이 필요해 안내로 끝난다
- 백업 파일은 `C:\ProgramData\NetDoc\backup\Pxx-날짜-시각.json`, 처방 스크립트는 다른 경로의 파일을 읽지 않는다

| 처방 | 백업 | 적용 | 확인 |
|---|---|---|---|
| P01 DNS 자동으로 | 어댑터·설정 앱 DNS | DNS 초기화 (설정 앱 DNS는 아래 제약 참고) | C06 |
| P02 DNS 기억 지우기 | - | 캐시 삭제 | C06, C07 |
| P03 IP 다시 받기 | - | DHCP 해제·갱신 | C03, C04 |
| P04 수동 IP를 자동으로 | 주소·게이트웨이·DNS | DHCP 켜기 | C03, C04 |
| P05 프록시 끄기 | 파일 (WinINet·WinHTTP·환경 변수) | 세 곳 모두 끄기 | C07, C08 |
| P06 와이파이 재연결 | - | 범위 안의 저장된 프로필로 연결 | C02, C04 |
| P07 어댑터 켜기·재시작 | 파일 | 장치 관리자·어댑터 켜기 | C01, C02, C04 |
| P08 와이파이 절전 끄기 | 전원 옵션 값 | 최대 성능 | C10 |
| P09 5GHz 우선 / P10 MIMO 절전 끄기 | 드라이버 값 | 드라이버 고급 속성 (한국어 값 이름 포함) | C02, C04 |
| P11 hosts 문제 줄 비활성화 | hosts 사본 | 해당 줄 앞에 `# NetDoc-disabled` (삭제 아님) | C07, C08 |
| P12 방화벽 차단 안내 | - | 안내문 (보안 프로그램 규칙일 수 있어 지우지 않음) | - |
| P13 학교·통신사 신고서 | - | 문제 위치·측정값을 담은 글, `NetDoc_data\reports\` | - |
| P14 와이파이 켜기 | 파일 | 무선 스위치 켜기 (WinRT) | C02 |
| P15 네트워크 서비스 켜기 | 파일 | WlanSvc·Dhcp·Dnscache 등 시작 | C02, C03, C06 |
| P16 IPv4 다시 켜기 | 체크 상태 | 어댑터 속성 TCP/IPv4 켜기 | C03 |
| P17 와이파이 로그인 페이지 | - | 안내 (캡티브 포털) | - |
| P18 시간 자동으로 맞추기 | 파일 | HTTP Date 기준 시간 설정 + 자동 동기화 | C07 |
| P19 공용 DNS로 임시 변경 | 파일 | 1.1.1.1, 8.8.8.8 | C06, C07 |
| P20 잘못된 경로 지우기 | 파일 | 인터넷을 가로채는 수동 경로 삭제 | C05, C08 |
| P21 MTU 기본값으로 | 파일 | 1500 | C03 |
| P22 네트워크 설정 초기화 | - | netsh 초기화 (재부팅 필요) | - |
| P23 방화벽 기본 차단 풀기 | 파일 | 나가는 연결 기본값을 허용으로 | C04, C08 |
| P24 더 좋은 공유기로 옮기기 | 지금 공유기(BSSID) | 같은 이름의 더 센 공유기에 BSSID를 지정해 연결 (WLAN API, 몇 초 끊김) | C02, C04 |

공통 함수(결과 출력·백업 파일 읽고 쓰기)는 `prescriptions/ps/_common.ps1` 하나에 있다.

P24 판단 기준(`checks/config.py`): 같은 이름(SSID) 공유기 중 점수(신호% + 5·6GHz면 10점, 신호 50% 이상일 때만)가 지금보다 15점 이상 높고 신호 60% 이상인 곳. 신호가 약하거나(C02 주의·문제) 무선 손실(C04)이 있을 때만 처방한다. 기본 검사는 저장된 목록만 읽고(연결 중 스캔은 ping 검사를 흔듦), 옮기기 직전에 새로 스캔해 후보가 아직 보이는지 확인한다. netsh는 BSSID를 골라 연결할 수 없어 `checks/ps/wlan_api.ps1`(WlanConnect)을 쓴다.

## 검증용 고장 (F01~F25)

관리자 권한 cmd에서 (원래 상태를 `eval\faults\state`에 저장하고, undo로 그대로 되돌림):

```bat
고장.bat F01 make     :: DNS를 1.2.3.4로
고장.bat F01 undo     :: 원래대로
고장.bat status       :: 지금 만들어 둔 고장 목록
```

| 고장 | 기대 원인·처방 | 고장 | 기대 원인·처방 |
|---|---|---|---|
| F01 DNS 1.2.3.4 | C06 P01 | F13 DHCP 서비스 꺼짐 | C03 P15 (이 PC에선 못 만듦) |
| F02 잘못된 게이트웨이(수동 IP) | C03 P04 | F14 IPv4 끔 | C03 P16 |
| F03 없는 프록시 | C08 P05 | F15 장치 관리자에서 끔 | C01 P07 |
| F04 hosts naver.com 고정 | C08 P11 | F16 PC 시계 400일 빠름 | C07 P18 |
| F05 어댑터 꺼짐 | C01 P07 | F18 WinHTTP 프록시 | C08 P05 |
| F06 방화벽 브라우저 차단 | C08 P12 | F19 수동 경로가 인터넷 가로챔 | C08 P20 |
| F07 2.4GHz 무선 손실 (직접) | C04 P09 | F20 MTU 1280 | C03 P21 |
| F08 와이파이 최대 절전 | C10 P08 | F21 자동 연결 끄고 끊기 | C02 P06 |
| F09 핫스팟 데이터 끄기 (직접) | C05 P13 | F22 방화벽 기본 차단 | C08 P23 |
| F10 정상 | - | F23 환경 변수 프록시 | C08 P05 |
| F11 비행기 모드 | C02 P14 | F24 설정 앱 방식 DNS 수동 | C06 P01 |
| F12 WLAN 서비스 꺼짐 | C02 P15 | F25 같은 이름의 약한 공유기에 붙음 | C02 P24 (공유기 2대 필요) |

### 자동 검증 (고장 → 진단 → 처방 → 되돌리기)

`eval\run_eval.bat` 더블클릭 → 관리자 권한 → 고장 번호 입력(Enter = 전체). 명령줄에서는 `eval\run_eval.bat --faults F01 F24 --repeat 4`.
고장 하나마다 만들기 → 검사 → 규칙·AI 진단 → 처방 적용 → 재진단 → 되돌리기 → 네트워크 복구 확인(안 되면 기본 복구 heal)을 하고,
`eval\results\eval_<시각>\`에 `summary.md`(표), `results.json`, `progress.log`를 남긴다.

검증 결과(5차, 2026-11-06, 실제 PC, 고장 21종): 원인 규칙 19/20·AI 19/20, 수리 18/18, 정상 PC 처방 제안 0, 원상복구 21/21. 회차별 기록은 [`docs/검증_기록.md`](docs/검증_기록.md).

## 개발 중 실행 (화면)

준비: Windows 10/11, Python 3.12, Ollama + 기반 모델 (`ollama pull qwen3.5:4b`). netdoc 모델은 넷닥이 켜질 때 `ai\Modelfile`로 자동으로 만들고, Modelfile이 바뀌면 다시 만든다

`시작.bat` 더블클릭 → 관리자 권한 확인 → 서버 시작 → 브라우저에서 `http://127.0.0.1:8765` 가 열린다.
(직접: `pip install -r requirements.txt` 후 `python -m server`)

진단 흐름: 기본 검사 10개(병렬) → 규칙 판정이 먼저 화면에 나옴 → AI(netdoc)가 원인을 추론해 'AI 소견'으로 덧붙임.

- 화면의 큰 진단명은 규칙 판정 기준, 처방 후보는 AI가 성공하면 AI 선택(카탈로그 검증 후)
- AI는 JSON 스키마로 답 형식을 강제하고, 형식이 틀리면 2회 재시도, 그래도 실패하거나 Ollama가 꺼져 있으면 규칙 결과로 표시
- 카탈로그에 없는 처방, 고칠 대상이 모두 정상인 처방은 버리고 '확인이 필요한 부분'에 기록
- 모든 검사가 정상이면 AI를 부르지 않음 (40초 절약)
- 서버 시작 때 모델을 예열해 두어(keep_alive 30분) 첫 진단의 대기 시간을 줄임
- 서버는 127.0.0.1 전용, 다른 Host·다른 사이트에서 온 요청은 거부
- 모든 진단은 `storage/netdoc.db`(SQLite)에 검사 결과·규칙 진단·AI 원문·최종 진단·실행 명령으로 저장
- '개발 도구'에서 시뮬레이션 고장(F01~F24, X01~X04)을 고르거나 AI를 끄고('규칙만') 비교할 수 있음

## 실행 (검사만, 명령줄)

```bat
cd <넷닥 폴더>
python -m checks                 :: 내 PC 실제 검사 (관리자 권한 PowerShell/cmd 권장)
python -m checks --sim F01       :: 시뮬레이션 고장 F01~F24, X01~X04
python -m checks --sim all       :: 시뮬레이션 전체 + 기대 결과 비교
python -m checks --replay runs\run_20261107_101500   :: 저장된 원자료로 다시 판정
python -m checks --only C04 C05  :: 일부 검사만
python -m checks --json          :: JSON 출력
```

`검사.bat`을 더블클릭해도 된다. 실제 검사 결과는 `runs/<run_id>/`에 원자료(`Cxx.json`), 판정(`findings.json`), 실행한 명령 기록(`audit.json`)으로 저장된다.

테스트: `pip install -r requirements.txt` 후 `python -m pytest`

## 구조

```
checks/
  c01_adapter.py ~ c10_power.py   검사 하나당 collect(명령 실행) + judge(규칙 판정)
  ps/*.ps1                        읽기 전용 PowerShell 스크립트 (ASCII, 값은 매개변수로만 받음)
  runner.py                       기준 정보 수집과 동시에 느린 명령(끊김 기록·설정·외부 ping) 시작 → 병렬 실행 → 저장
  diagnose.py                     규칙 진단 (netdoc LLM과 같은 출력 형식, LLM 실패 시 대체·'규칙만' 비교군)
  simulate.py                     고장 시나리오 원자료 (화면·AI 개발과 테스트용)
  summary.py                      LLM 입력 텍스트
  config.py                       판정 기준값
gateway/readonly.py               도구 게이트웨이: 화이트리스트·인자 검사·감사 기록
ai/netdoc.py                      Ollama 호출, 출력 검증, 재시도, 예열
ai/Modelfile, ai/schema.json      netdoc 모델 정의, 출력 형식
prescriptions/catalog.py          처방 카탈로그 P01~P24, 적용 조건
prescriptions/engine.py           백업→적용→확인→되돌림→재진단→전후 비교
prescriptions/report.py           P13 신고서, P12 방화벽 안내, P17 로그인 페이지 안내
prescriptions/ps/*.ps1            처방 스크립트 (backup / apply / restore), 공통 함수 _common.ps1
gateway/write.py                  설정 변경 명령 카탈로그 (사용자 승인 필수)
eval/faults/fault.ps1             검증용 고장 만들기·되돌리기 (F01~F25, heal)
eval/run_eval.py                  실제 고장 자동 검증
docs/고장_목록.md                  네트워크가 고장 나는 경우 45가지와 탐지·처방
storage/db.py                     SQLite 기록 저장소
server/main.py                    FastAPI (127.0.0.1 전용)
server/orchestrator.py            검사 → 규칙 → AI → 병합 → 저장, 진행 이벤트(SSE)
web/                              화면 (HTML·CSS·JS, 외부 파일 없음)
tests/
```

## 검사와 판정 기준

| # | 검사 | 방법 | 정상 | 주의 | 문제 |
|---|---|---|---|---|---|
| C01 | 어댑터 | Get-NetAdapter | 켜짐 | | 꺼짐/없음 |
| C02 | 와이파이 | netsh wlan show interfaces, 무선 스위치(WinRT) | 신호 70%↑ | 40~69% | 40% 미만, 미연결, 비행기 모드 |
| C03 | IP | Get-NetIPAddress/Interface/Route | 자동 IP | 수동 설정 | 169.254.x.x, IP 없음 |
| C04 | 게이트웨이 ping | ICMP 50회 (0.2초 간격) | 손실 1%↓ | 1~3% | 3% 초과 |
| C05 | 외부 ping | 8.8.8.8 50회 (전부 실패 시 1.1.1.1 확인) | 손실 1%↓ | 1~3%, 8.8.8.8만 막힘 | 3% 초과, 전부 실패 |
| C06 | DNS | Resolve-DnsName -Server (캐시·hosts 우회) ×3, 동시에 공용 DNS 대조 | 성공, 100ms↓ | 느림, 일부 실패 | 전부 실패 |
| C07 | 웹 접속 | Invoke-WebRequest (시스템 프록시 경유) + TCP 443 직접 | 성공 | | 실패 |
| C08 | 프록시·hosts·방화벽 | 레지스트리, hosts, Get-NetFirewallRule | 없음 | 낯선 항목 | 응답 없는 프록시, 주요 사이트 hosts 고정, 브라우저 차단 |
| C09 | 끊김 기록 | WLAN-AutoConfig 이벤트 3일 + 절전 이벤트 | 비정상 5회 미만 | 5~9회 | 10회 이상 |
| C10 | 절전 | 전원 옵션 무선 절전, 어댑터 고급 속성 | 꺼짐 | 켜짐 | |

C09는 사용자가 끊은 것, 절전·종료 전후 2분, 다른 와이파이로 이동한 끊김을 정상으로 빼고 센다.
C10의 '켜짐'은 Windows 기본값(전원 연결 최대 성능, 배터리 중간 절전)보다 강한 절전일 때만이다.

## 알려진 제약

- Windows 11 24H2부터 `netsh wlan`은 위치 권한이 꺼져 있으면 신호·대역을 주지 않는다. 이때 C02는 어댑터 상태로 연결 여부만 판정하고 "위치 권한 필요"를 표시한다.
- 블루투스 '켜짐'은 무선 스위치 상태이며, 실제로 장치를 쓰고 있는지는 아니다.
- 드라이버 고급 속성 이름은 제조사마다 달라 1차는 Intel AX211 기준이다.
- Windows 11 설정 앱에서 와이파이 DNS를 수동으로 바꾼 경우, 넷닥은 찾아내지만(C06 "수동, 이 와이파이 전용 설정") P01로 아직 되돌리지 못한다. Windows가 다시 연결할 때 값을 다시 써넣는다. (보류)
- F13(DHCP 서비스 끄기)은 이 PC의 Windows에서 보호 서비스가 의존해 만들 수 없어 시뮬레이션으로만 검증한다.

## 생성형 AI 사용 내역

- 넷닥 안의 AI: 로컬 Ollama의 qwen3.5:4b 기반 netdoc 모델(`ai/Modelfile`). 검사 결과로 원인을 추론하고 카탈로그의 처방 ID만 고른다. 외부로 아무것도 보내지 않는다.
- 개발 도구: 코드·테스트·문서 작성과 실제 PC 검증 결과 분석에 Anthropic Claude를 사용했다. 모든 변경은 자동 테스트와 실제 PC 고장 검증으로 확인했다.
