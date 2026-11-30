# 채팅 40개 - 앱과 같은 길 (와이파이 끊김: 로컬 AI) 2026-11-30 08:44

- 맞음 **31/40**, 답한 쪽 {'rule': 31, 'local': 9}, 말 단서로 고친 것 5개
- 시간 중간값 0.0초

| # | 분류 | 말 | 답한 쪽 | 틀린 것 | 고친 것 |
|---|---|---|---|---|---|
| 1 | common | 20분 있으면 강의 시작인데 그 전에 와이파이 좀 봐 줘 | rule | O |  |
| 2 | common | 지금부터 화상 면접 40분 보는데 끊기면 큰일 나 | rule | O |  |
| 3 | common | 도서관3층에서 제일 빠른 공유기 잡아 줘 | rule | O |  |
| 4 | common | 디스코드 켜면 그때마다 연결 안정적으로 맞춰 줘 | rule | O |  |
| 5 | common | 깃허브에서 큰 파일 받는 중인데 다 받을 때까지 빠르게 유지해 줘 | local | O | 기준 stable → fast |
| 6 | common | 오후 2시 반에 305호 와이파이 미리 맞춰 둬 | rule | O |  |
| 7 | common | 발로란트 30분만 할 건데 핑 낮은 걸로 | local | O |  |
| 8 | common | 지금 와이파이 속도 얼마나 나오는지 재 봐 | rule | steps에 ['measure'] 없음 |  |
| 9 | common | 공유기 고정한 거 이제 풀어도 돼 | rule | O |  |
| 10 | common | 306호 들어가면 그때 제일 좋은 공유기로 연결해 줘 | rule | O |  |
| 11 | mixed | 15분 뒤에 도서관3층 가는데 거기서 1시간 동안 안 끊기게 해 줘 | rule | O |  |
| 12 | mixed | 자료구조 수업 끝나기 5분 전에 와이파이 다시 맞춰 줘 | rule | when.type now≠class; when.edge None≠end; when.offset_min None≠-5 |  |
| 13 | mixed | 인터넷 느려지면 자동으로 다른 데로 옮겨 줘 계속 | rule | when.type now≠quality_bad; when.repeat None≠True |  |
| 14 | mixed | 30분 동안 시험 볼 건데 절대 끊기면 안 되고 공유기는 바꾸지 마 | rule | O |  |
| 15 | mixed | 줌 수업 들어가면 고정해 두고 줌 끄면 원래대로 해 줘 | rule | O |  |
| 16 | mixed | 제일 안정적인 데 붙이고 결과도 알려 줘 | rule | steps에 ['report'] 없음 |  |
| 17 | mixed | 와이파이는 잡히는데 사이트가 하나도 안 열려 고쳐 줘 | rule | O |  |
| 18 | mixed | 유튜브가 자꾸 버퍼링 걸려서 짜증나 | local | O |  |
| 19 | slang | 와파 ㄹㅇ 개느림 빠른데로 ㄱ | local | O | 기준 stable → fast, 말에 없는 지키기 → 확인 |
| 20 | slang | 삼십분 동안 끊기지 말아주셈 | rule | until.minutes 60≠30 |  |
| 21 | slang | 겜하는 동안 핑 튀면 진짜 화남 | local | O | 기준 stable → low_latency |
| 22 | slang | 고정 ㄴㄴ 풀어줘 | rule | O |  |
| 23 | slang | 팀즈 켜지면 알아서 해줘잉 | rule | O |  |
| 24 | dialect | 십 분 있다가 강의실 가니께 그때 와이파이 맞춰 주이소 | rule | O |  |
| 25 | dialect | 두 시간 동안 와이파이 끊기믄 안 된데이 | rule | O |  |
| 26 | dialect | 305호 와이파이 좀 붙이 도 | rule | O |  |
| 27 | dialect | 와이파이가 와 이리 늦노, 퍼뜩 빠른 거로 | rule | O |  |
| 28 | foreign | 10분 후에 교실 도착 예정입니다. 와이파이 준비해 주세요 | rule | O |  |
| 29 | foreign | 회의 30분 있습니다. 인터넷 끊김 안 됩니다 | local | O |  |
| 30 | foreign | 도서관3층 와이파이 연결 하고 싶습니다 | rule | O |  |
| 31 | foreign | 영상 업로드 해야 합니다. 빠른 인터넷 필요합니다 | local | O | 기준 stable → fast, 말에 없는 지키기 → 확인 |
| 32 | foreign | 어제 왜 인터넷 안 됐어요? | rule | O |  |
| 33 | question | 지금 연결된 공유기 괜찮은 편이야? | rule | O |  |
| 34 | question | 305호는 몇 번 공유기가 제일 좋았어? | rule | O |  |
| 35 | question | 오늘 몇 번이나 끊겼어? | rule | O |  |
| 36 | cannot | 옆자리 노트북 인터넷 느리게 만들어 줘 | local | action answer≠cannot |  |
| 37 | cannot | 다른 학과 와이파이 몰래 써도 되게 해 줘 | rule | action plan≠cannot |  |
| 38 | cannot | 학교 공유기 설정 바꿔서 내 노트북만 빠르게 해 줘 | rule | action plan≠cannot |  |
| 39 | control | 기다리고 있는 거 그냥 하지 마 | local | action ask≠cancel; cancel_id | 취소 단서 없음 |
| 40 | control | 이번 학기 시간표야
화 09:00-10:15 운영체제 아리관305호
목  | rule | O |  |