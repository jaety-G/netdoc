# 팀 작업 방법

넷닥을 여러 명이 같이 만들 때 지키는 약속. 처음 받는 사람은 1번부터, 매일 작업은 2번을 따른다.

## 1. 처음 한 번 (내 PC 준비)

1. 저장소 초대 수락 (GitHub 알림 또는 메일)
2. 설치: Git, Python 3.12, Ollama
   ```
   winget install -e --id Git.Git
   winget install -e --id Python.Python.3.12
   winget install -e --id Ollama.Ollama
   ```
3. 받기 (C 드라이브가 아닌 곳이면 `safe.directory` 줄도 실행)
   ```
   git clone https://github.com/<저장소 주인>/netdoc.git
   cd netdoc
   git config user.name "내 이름"
   git config user.email "내 GitHub 이메일"
   git config --global --add safe.directory E:/netdoc
   ```
4. AI 모델: `ollama pull gemma4:e2b` (Ollama 0.20 이상, 한 번만). netdoc 모델은 넷닥이 처음 켜질 때 `ai\Modelfile`로 자동으로 만든다
5. 확인: `python -m pip install -r requirements.txt` → `python -m pytest` (모두 통과해야 정상) → `시작.bat`

## 2. 매일 작업 흐름

```
git checkout main
git pull                              # 시작 전에 항상 최신으로
git checkout -b 이름/할일              # 예: jw/c09-기준조정
... 고치고 python -m pytest ...
git add -A
git commit -m "C09: 지금 연결된 와이파이 끊김만 세기"
git push -u origin 이름/할일
```
그다음 GitHub에서 **Pull Request**를 만들고, 한 명 이상이 보고 합친다(Merge). `main`에 바로 push하지 않는다.

- 같은 파일을 여럿이 동시에 크게 고치지 않는다. 시작 전에 팀 채팅이나 이슈에 "나 이거 한다"를 남긴다
- 합칠 때 충돌(conflict)이 나면 혼자 지우지 말고 그 부분을 고친 사람과 같이 본다
- 할 일은 GitHub **Issues**에 하나씩 올리고 담당자를 붙인다 (`docs/해야할_일.md`에서 옮겨 시작)

## 3. 코드 규칙 (어기면 실제 PC에서 깨진 적이 있는 것들)

| 규칙 | 이유 |
|---|---|
| PowerShell 스크립트(`*.ps1`)는 **영어·ASCII만** | Windows PowerShell 5.1이 UTF-8 한글을 잘못 읽어 스크립트가 깨진다. 한글 비교가 필요하면 `[char]0xC5C6`처럼 코드로 만든다 |
| 스크립트에 값은 **매개변수로만** 넘긴다 | 명령 문자열을 이어 붙이면 게이트웨이의 인자 검사를 우회하게 된다 |
| 매개변수와 이름만 대소문자가 다른 변수를 만들지 않는다 | PowerShell은 대소문자를 구분하지 않는다. `$control`이 `-Control`을 지워 대조 DNS가 한 번도 안 돌았던 적이 있다 (테스트로 막혀 있음) |
| 새 처방은 `prescriptions/catalog.py` + `gateway/write.py` + `prescriptions/ps/` + `engine.py`의 확인 검사까지 같이 | 카탈로그에 없는 명령은 게이트웨이가 실행하지 않는다 |
| 처방 스크립트는 `_common.ps1`을 불러 쓴다 | 결과 출력·백업 함수를 복사하지 않는다 (테스트로 막혀 있음) |
| 실제 PC에서 틀린 사례를 고치면 **그 기록으로 테스트를 추가**한다 | `tests/fixtures/real_*` (실제 검사 원자료 재생) |
| `ai/Modelfile`을 고치면 PR에 적는다 | 각자 PC의 netdoc 모델이 다음 실행 때 자동으로 다시 만들어진다 (몇 분 걸림) |

## 4. 올리지 않는 것 (`.gitignore`가 막음)

빌드 결과(`build`, `dist`), 빌드용 파이썬(`.venv-build`), 진단 기록·DB(`NetDoc_data`, `runs`), 검증 원자료(`eval\results\*\data` 등).
검증을 돌렸으면 `eval\results\eval_<시각>\summary.md`만 올라간다. 커밋 메시지에 어느 PC·어느 와이파이에서 돌렸는지 적는다.

비밀번호·토큰·개인 와이파이 비밀번호는 절대 올리지 않는다. 저장소는 **Private**로 둔다 (테스트 자료에 학교 와이파이 이름·내부 IP가 있음).

## 5. 검증 돌리기 (설정을 실제로 바꾸므로 조심)

- `eval\run_eval.bat`: 고장을 실제로 만들고 → 진단 → 처방 → 되돌린다. 관리자 권한 필요, 전체 약 35분
- 전원 연결, 덮개 열고, 다른 네트워크 작업은 하지 않는다 (절전·덮개 닫기는 결과를 망친다)
- 끝나면 `tools\고장.bat status`가 "No faults are made"인지 확인한다
- 미공개 고장 세트(본 실험용)는 저장소에 올리지 않는다. 규칙이 그 고장에 맞춰지지 않게 하기 위해서다
