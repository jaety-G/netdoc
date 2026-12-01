# NetDoc (넷닥) — Claude Code 작업 안내

## 대화
- 모든 대답은 한국어로. 전문 용어보다 쉬운 말로 (예: "부품으로 조립" 같은 개발자 말투 피하기).
- 단, 표준 기술 용어는 원어로 (latency/RTT, jitter, packet loss, throughput, BSSID, RSSI 등). "흔들림"처럼 바꿔 부르지 않는다 (11/26).
- 글(발표자료·README 문장)은 고치기 전에 먼저 알려 주고, 요청받았을 때만 고친다.

## 무엇인가
2026 안양대학교 AI 경진대회 출품작. Windows 노트북용 와이파이 AI. 이름 넷닥 = 네트워크 닥터 (화면 부제도 '네트워크 닥터', '와이파이 비서'는 안 씀, 11/30).
- 메인 기능(0.10.0): 채팅으로 부탁하면 AI가 작업 계획(언제·무엇을·얼마 동안·우선순위·제한)을 만들고 실행.
  정해진 모드는 없다. 부탁은 무궁무진하므로 AI가 when/steps/until/goal/limits 칸을 매번 채운다 (`assist/plan.py`).
- 강의실별 최적 공유기(BSSID) 학습: 밴딧(톰슨 샘플링, `assist/bandit.py`) + 자동 연결·연결 유지(`assist/runner.py`, 화면·대화에서는 '지키기' 대신 '연결 유지', 11/30).
- 화면(0.10.0): 탭 없이 왼쪽 대화 + 오른쪽 실시간 모니터(`/api/assist/live`, 공유기가 바뀐 순간 표시). 공유기는 MAC 대신 이름('아리관306호 1번 공유기', 강의실마다 1번부터, `Brain.ap_name`·`ap_room_number`), AI에도 이름만.
- 고장 고치기(진단 C01~C10 → 처방 P01~P25)와 속도 개선은 부가 기능. 대화로 부탁("인터넷이 안 돼")하고 진행은 오른쪽 칸.
- 설계 원칙: 말은 AI가 알아듣고, 판정과 안전은 규칙이 맡는다 (12/2). 연결됨은 Gemini 답을 규칙이 덮어쓰지 않고 빠진 칸 채우기·틀 검사만,
  끊김은 규칙(`quick_parse`)이 먼저·모르는 말만 로컬 AI. 공유기 고르기·연결 품질·고장 판정은 규칙과 밴딧. AI가 꺼져도 규칙으로 동작.

## 구조
- `assist/` 채팅 비서 (agent, plan, runner, bandit, brain, net(LiveNet/SimNet), service, db). 시간표 기능은 11/30에 뺌
- `server/` FastAPI, 127.0.0.1:8765 전용 (`main.py` VERSION, `assist_api.py` /api/assist/*)
- `ai/` Gemini(`gemini.py`, 메인) + Ollama `gemma4:e2b` 로컬 대체(`netdoc.py`, `Modelfile`)
- `gateway/` 명령 화이트리스트·인자 검사, `checks/ps/*.ps1` PowerShell 스크립트
- `web/` 화면 (index.html, chat.js/css 대화·실시간 모니터, app.js 공통 함수·고치는 중, style.css 바탕), `eval/` 로컬 LLM 비교, `tests/`
- `assist/collect.py` 강의실 공유기 데이터 모으기 (Windows 전용, `python -m assist.collect 장소`)
- 문서: `README.md`, `docs/설계_방향.md`, `docs/목적과_목표.md`, `docs/해야할_일.md`, `docs/검증_기록.md`, `docs/고장_목록.md`

## 실행·확인
- 테스트: `python -m pytest` (전부 통과해야 함, 마지막 기준 380개 통과)
- 실행: `시작.bat`, exe 빌드: `build.bat` (PyInstaller, `netdoc.spec` — 새 모듈·웹 파일은 spec에도 추가)
- Windows가 아닌 곳이나 `--sim`(`tools\가상캠퍼스.bat`, 8766번 포트)에서는 SimNet(가상 캠퍼스)·SimClock으로 동작

## 꼭 지킬 것
- PowerShell 스크립트는 ASCII만 (PowerShell 5.1).
- Gemini API 키는 절대 커밋 금지 (`ai_settings.json`은 gitignore). 키는 URL이 아니라 `x-goog-api-key` 헤더로.
  exe에 키를 넣지 않는다. 설정 GET은 가린 키만 돌려준다. `dist/NetDoc_data/ai_settings.json`의 키 값을 출력·인용하지 않는다.
- 모든 PC 변경 명령은 gateway(화이트리스트·인자 검사·승인·백업)를 거친다.
- 개인정보: 저장/연결 가능한 SSID만 기록, 핫스팟 이름은 저장 안 함 (`assist/net.py` normalize: 연결할 수 있는 공유기만 남김).
- 커밋·푸시는 사용자가 직접 한다. Claude는 커밋 메시지를 `.git/NETDOC_MSG.txt`에 써 둔다.
  사용자는 `git add -A` → `git commit -F .git\NETDOC_MSG.txt` → `git push`.

## 일정
- 11/23 본선 진출 발표 → 12/1 18:00 최종 제출 (PPT 15장, 소스+README, 2분 영상) → 12/3 본선 (발표 5분·시연 5분·질의 5분)
- 11/30: 1.0.0 완성판. 제출할 것은 없고, 목표는 완성(파일·구조·깃허브 정리까지)
- 데이터는 공개·직접 수집·시뮬레이션만. 생성형 AI 사용 내역 공개 필요.
- 검증 방법(예선 자료 10장): 채팅으로 부탁 → 실행 결과 확인, 40개 중 36개 이상 해결이 목표.

## 남은 일 (제안만 된 것, 사용자 확인 후 진행)
- 개인정보 대책: 입력 마스킹, 첫 사용 안내, 외부 AI 끄기 스위치, 보내는 문맥 줄이기, 기록 지우기 버튼(30일 보관)
- 공유기 옮길 때 API 끊김: 채팅 Gemini 12초·실패 뒤 20초 휴식은 11/25에 함. 남은 것: 옮기는 중엔 채팅 미루기
- 시연용: 데모 초기화 버튼, 팀 수집 데이터 합치기 (실시간 그래프는 11/25 실시간 모니터로 함)
- 채팅 시험 40개 세트 만들고 실행 (`eval/utterances.json` 참고, 규칙만은 20/40)
