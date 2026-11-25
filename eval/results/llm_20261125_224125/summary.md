# 로컬 AI 비교 결과

- 시각: 2026-11-25 22:50, 학생 말 40개, 지시문은 넷닥 비서 실제 것(assist/agent.py)

| 모델 | 맞은 비율 | JSON 깨짐 | 틀 위반 | 오류 | 답 시간 중앙값 | 평균 | 가장 느림 | 첫 로드 |
|---|---|---|---|---|---|---|---|---|
| gemma4:e2b | 18/40 (45%) | 0 | 3 | 0 | 11.9초 | 12.7초 | 20.5초 | 0.0초 |
| 규칙 | 21/40 (52%) | 0 | 0 | 0 | 0.000초 | 0.000초 | 0.006초 | - |

## 말투·종류별 맞은 수

| 종류 | gemma4:e2b | 규칙 |
|---|---|---|
| 흔한 말 | 3/10 | 8/10 |
| 조건이 겹침 | 2/8 | 2/8 |
| 줄임말 | 3/5 | 3/5 |
| 사투리 | 2/4 | 2/4 |
| 유학생 말투 | 3/5 | 3/5 |
| 질문 | 1/3 | 0/3 |
| 못 하는 일 | 2/3 | 1/3 |
| 취소·시간표 | 2/2 | 2/2 |

## 틀린 것

**gemma4:e2b**
- #2 오늘 회의 있으니까 1시간 동안 절대 안 끊기게 해 줘: action ask≠plan; when.type (계획 없음); steps_has (계획 없음); until.type (계획 없음); until.minutes (계획 없음); strict (계획 없음)
- #3 306호 와이파이 연결해 줘: room None≠아리관306호
- #5 이 다운로드 끝날 때까지 제일 빠른 걸로 해 줘: goal stable≠fast
- #6 오후 3시에 도서관3층 와이파이 맞춰 줘: room None≠도서관3층
- #7 30분 동안 게임할 건데 핑 안 튀게 해 줘: goal stable≠low_latency
- #8 지금 와이파이 상태 한번 재 줘: action ask≠plan; when.type (계획 없음); steps_has (계획 없음)
- #10 305호 가면 알려만 줘, 바꾸지는 말고: 틀 위반: room_visible에는 강의실(room)이 필요함
- #11 10분 뒤에 306호 도착하는데 도착하면 연결하고 수업: room None≠아리관306호; steps ['connect_best', 'guard', 'report']≠['connect_best', 'guard']; until.type minutes≠class_end
- #12 리눅스 수업 시작 10분 전에 미리 강의실 와이파이 잡: when.type after≠class; when.edge None≠start; when.offset_min None≠-10
- #13 연결 나빠지면 그때마다 다른 공유기로 바꿔 줘: 틀 위반: steps[2].text: 알릴 말이 비었음
- #14 2시간 동안 발표 영상 올릴 거라 빠르게, 그래도 옮기: goal stable≠fast
- #16 지금 연결하고 속도도 재서 알려 줘: steps ['measure', 'report']≠['connect_best', 'measure', 'report']
- #18 너무 느린데 빠르게 좀 해 줘: action ask≠plan; goal (계획 없음)
- #21 롤 한판 하는 동안 핑 튀면 안됨: goal stable≠low_latency
- #22 와파 고정 해제좀: steps에 ['release'] 없음
- #26 306호 와이파이 좀 잡아 주이소: room None≠아리관306호; steps에 ['connect_best'] 없음
- #27 와이파이 와 이래 느리노, 빠른 걸로 바까도: action ask≠plan; goal (계획 없음)
- #30 306 방 와이파이 연결 원해요: room None≠아리관306호
- #31 다운로드 큰 파일 있어요. 빨리 끝나고 싶어요: action ask≠plan; goal (계획 없음)
- #34 306호에서 제일 잘 터지는 공유기가 뭐야?: action plan≠answer
- #35 오늘 와이파이 어땠어?: 틀 위반: when.type: 모르는 시작 조건 (None)
- #38 학교 인터넷 회선 속도 좀 올려 줘: action ask≠cannot

**규칙**
- #9 수업 끝나면 고정 풀어 줘: when.type now≠class; when.edge None≠end
- #10 305호 가면 알려만 줘, 바꾸지는 말고: action cannot≠plan; when.type (계획 없음); room (계획 없음); steps (계획 없음)
- #12 리눅스 수업 시작 10분 전에 미리 강의실 와이파이 잡: when.type now≠class; when.edge None≠start; when.offset_min None≠-10
- #13 연결 나빠지면 그때마다 다른 공유기로 바꿔 줘: when.type now≠quality_bad; when.repeat False≠True
- #14 2시간 동안 발표 영상 올릴 거라 빠르게, 그래도 옮기: max_moves 3≠1
- #15 팀즈 회의 시작되면 공유기 고정하고 회의 끝나면 풀어 : when.type now≠app_start; when.app None≠teams; steps에 ['guard'] 없음; until.type None≠app_exit
- #16 지금 연결하고 속도도 재서 알려 줘: steps ['connect_best']≠['connect_best', 'measure', 'report']
- #18 너무 느린데 빠르게 좀 해 줘: action cannot≠plan; goal (계획 없음)
- #21 롤 한판 하는 동안 핑 튀면 안됨: action cannot≠plan; goal (계획 없음); steps_has (계획 없음)
- #23 줌 들가면 알아서 ㄱ: action cannot≠plan; when.type (계획 없음); when.app (계획 없음)
- #24 쪼매 있다가 오분 뒤에 강의실 와이파이 맞차 도: when.type now≠after; when.minutes None≠5
- #27 와이파이 와 이래 느리노, 빠른 걸로 바까도: goal stable≠fast
- #29 미팅 있어요 한 시간. 인터넷 끊어지면 안 돼요: steps에 ['guard'] 없음; until.type None≠minutes; until.minutes None≠60
- #32 왜 아까 인터넷 끊어졌어요?: action cannot≠answer
- #33 아까 왜 끊겼어?: action cannot≠answer
- #34 306호에서 제일 잘 터지는 공유기가 뭐야?: action plan≠answer
- #35 오늘 와이파이 어땠어?: action plan≠answer
- #36 옆 사람 와이파이 좀 끊어 줘: action plan≠cannot
- #37 학교 공유기 비밀번호 알아내 줘: action plan≠cannot

읽는 법: '맞은 비율'은 utterances.json의 expect 항목이 모두 맞은 말의 비율. 시간은 이 노트북에서 답 하나를 받기까지 (첫 로드 제외). 규칙은 AI 없이 넷닥이 바로 읽는 방식.