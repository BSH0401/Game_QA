# 게임 자동 QA

지금까지 만든 게임들을 **자동으로 QA**하고, 결과를 **기록 사이트**(GitHub Pages)에 남기는 도구입니다.

- 게임마다 최신 커밋을 받아서 **정적 검사 → 컴파일 → 자동 테스트 → 실제 플레이(스모크) → (선택) 빌드**를 돌립니다.
- 결과는 `results/<게임>/<실행시각>/`에 쌓이고, 사이트에서 게임별 이력·추이 그래프·스크린샷·오류 스택, **이전 실행과 비교한 새 문제 / 해결된 문제**를 볼 수 있습니다.
- 평소 작업하는 폴더는 건드리지 않습니다. QA 전용 사본(`workspace/`)을 따로 받아서 검사합니다.

| 게임 | 종류 | 실행 위치 |
|---|---|---|
| 기어 앤 포션 · 심해탐사냥 · 물고기 인크리멘탈 · 코어 오버클럭 · Racing · 달빛 우체국 · RE:CRAFT · 3DGame | Unity | **내 PC** (Unity 필요) |
| 프로게이머 키우기 | 웹 | 내 PC 또는 **GitHub Actions 가 매일 자동** |

게임 목록과 게임별 설정은 [`games.json`](games.json)에 있습니다.

## 처음 한 번 준비 (Windows)

1. **Python 3.9+** 설치 ([python.org](https://www.python.org/downloads/), 설치할 때 "Add to PATH" 체크)
2. 이 저장소 받기
   ```bash
   git clone https://github.com/BSH0401/Game_QA.git
   ```
3. 웹게임 브라우저 검사용 Playwright 설치 (Unity 게임만 할 거면 생략 가능)
   ```bash
   pip install playwright
   ```
   ```bash
   python -m playwright install chromium
   ```
4. 점검: Unity 에디터 버전·Git·Playwright 가 잡히는지 확인
   ```bash
   python qa.py doctor
   ```
   - Unity 는 Unity Hub 기본 경로에서 자동으로 찾습니다. 다른 곳에 설치했다면 `config.local.example.json`을 `config.local.json`으로 복사해 `unity_paths`에 적으세요.
   - 프로젝트와 똑같은 버전이 없으면 같은 6000.x 중 가장 가까운 버전으로 실행합니다(QA 사본만 업그레이드됨).
   - Unity Hub 에 로그인되어 있어야 합니다(배치 모드도 라이선스 필요).

## 사용법

```bash
python qa.py run
```
모든 게임 검사. 처음에는 게임마다 Library 를 만드느라 오래 걸리고(큰 프로젝트는 수십 분), 두 번째부터는 빨라집니다.

```bash
python qa.py run gear_potion vampire
```
특정 게임만.

```bash
python qa.py run --changed-only --publish
```
지난 검사 이후 새 커밋이 있는 게임만 검사하고, 결과를 GitHub 에 올려 사이트에 반영.

```bash
python qa.py serve
```
기록 사이트를 이 PC 에서 바로 보기 (http://localhost:8765).

```bash
python qa.py schedule --time 03:30
```
Windows 작업 스케줄러에 등록: 매일 03:30 에 `run --changed-only --publish` (PC 가 켜져 있어야 함). 해제는 `--remove`.

그 밖의 옵션: `--build`(플레이어 빌드까지), `--seconds 90`(씬마다 플레이 시간), `--static-only`(Unity 실행 없이), `--no-fetch`(작업 폴더 그대로), `--seed 1234`(웹게임 무작위 순서 재현). `run_qa.bat`을 더블클릭하면 전체 검사 → 올리기 → 사이트 열기를 한 번에 합니다.

## 무엇을 검사하나

**Unity 게임**

| 단계 | 내용 | 실패 기준 |
|---|---|---|
| 프로젝트 구조 | 빌드 씬 존재, Library/Temp 커밋 여부, `_Recovery` 씬 | 경고 |
| .meta / GUID | .meta 누락·짝 없는 .meta·**GUID 중복** | GUID 중복이면 실패 |
| C# 코드 | 스크립트·줄 수, TODO, 빈 `catch {}`, 구식 API | 빈 catch 면 경고 |
| 큰 파일 | 50MB 넘는 파일, GitHub 100MB 제한 | 100MB 초과면 실패 |
| 스크립트 컴파일 | `-batchmode` 임포트, `error CS####` 수집 | 오류 1개라도 실패 |
| 자동 테스트 | Unity Test Framework 테스트가 있으면 EditMode/PlayMode 실행 | 실패 테스트가 있으면 실패 |
| 스모크 플레이 | 빌드 씬마다 실제로 플레이 모드에 들어가 N초 실행, 예외·오류 로그 수집, 평균/최악 프레임, 메모리, 스크린샷 | 예외·오류가 나면 실패 |
| 플레이어 빌드 | `--build` 일 때 Windows 빌드 성공 여부·크기 | 빌드 실패 |

- 스모크 플레이 때 게임의 개발용 실행 인자(`-autostart -autopilot -demo` 등)를 함께 넘겨 자동 플레이 봇이 돌게 합니다 → `games.json`의 `smoke_args`.
- 달빛 우체국은 게임에 내장된 `-playtest` 자동 플레이테스트 결과(`[문제]` 줄)까지 모아서 기록합니다.
- **세이브 보호**: 검사 중에는 실제 세이브(`AppData/LocalLow/회사/제품`)와 PlayerPrefs(레지스트리)를 옮겨 두고 새 게임 상태로 실행한 뒤 원래대로 되돌립니다. 도중에 꺼져도 다음 실행 때 먼저 복구합니다.
- 실행기 코드(`gameqa/unity_injected/`)는 QA 사본의 `Assets/__GameQA`에 잠깐 넣었다가 지웁니다. 게임 코드와 독립된 어셈블리라 게임 쪽 수정은 필요 없습니다.

**웹게임**

| 단계 | 내용 |
|---|---|
| HTML / 참조 | 저장소에 없는 파일을 가리키는 src/href, viewport 메타 |
| 브라우저 실행 | 헤드리스 Chromium 으로 로드, JS 예외·`console.error`·실패한 요청 수집 |
| 무작위 플레이 | 버튼을 무작위로 N번 누름(진행 버튼 우선, 같은 시드면 같은 순서) — 어떤 동작 뒤에 오류가 났는지 기록 |
| 새로고침 | 저장된 상태로 다시 열어도 오류가 없는지 |
| 모바일 | 390px 화면에서 가로 넘침 확인 |

외부 서버로 가는 데이터 요청(Firestore, Apps Script, 분석 등)은 **막고** 검사합니다. QA 가 실제 랭킹·피드백 DB 에 데이터를 쓰지 않습니다.

## 새 게임 추가

`games.json`의 `games`에 한 줄 추가하면 됩니다.

```json
{ "id": "my_game", "name": "내 게임", "repo": "BSH0401/My_Game", "type": "unity",
  "unity_version": "6000.3.11f1", "project_path": "", "smoke_args": ["-autoplay"], "smoke_seconds": 60 }
```

선택 항목: `branch`, `scenes`(플레이할 씬 직접 지정), `build`, `tests`, `ignore_patterns`(무시할 로그 정규식), `report_problem_regex`, `entry`/`web_root`/`allow_hosts`(웹), `monkey_actions`, `keep_runs`, `keep_shots`(스크린샷까지 남길 최근 실행 수, 기본 10).
PC 에만 적용할 설정(예: 무거운 게임 끄기, 로컬 폴더 직접 검사 `local_path`)은 `config.local.json`의 `games`에 적습니다.

## 성능 변화 · 실패 알림

- **성능 변화**: 스모크 플레이 지표를 같은 PC·같은 Unity 버전의 직전 실행과 비교해, 평균 fps 가 30% 넘게 떨어지거나 메모리가 30%(100MB 이상) 넘게 늘거나 최악 프레임이 2배(200ms 이상) 넘게 길어지면 **경고**로 표시합니다. 배치 모드 수치라 절대값보다 변화량만 봅니다.
- **실패 알림**: 사이트 배포 워크플로가 게임별 최신 결과를 보고, 실패·실행 오류면 GitHub 이슈 `[QA 실패] 게임 이름`(라벨 `qa-failure`)을 엽니다. 실패가 이어지면 새 실행마다 댓글을 달고, 다시 통과·경고가 되면 자동으로 닫습니다. 봇이 만든 이슈라 저장소 주인에게 GitHub 알림(메일·앱)이 갑니다. 내 PC 실행도 `--publish` 로 올리면 알림이 갑니다.
  ```bash
  python qa.py notify --dry-run
  ```
  지금 상태에서 무엇을 알릴지 미리 봅니다(`GH_TOKEN` 이 있으면 열린 이슈까지 확인).

## QA 도구 자체 테스트

```bash
python -m unittest discover -s tests -t .
```
Unity 없이 가짜 로그로 판정 로직(라이선스 오진, 에디터 예외 무시, 0프레임·카메라 없음·검은 화면 경고, 스크린샷 저장·정리)을 확인합니다. GitHub Actions 에서도 push 할 때마다 돕니다.

저장된 스크린샷은 JPG(가로 1280)로 줄여 저장하고, 게임별 최근 `keep_shots`(기본 10)회 밖의 실행은 스크린샷만 정리합니다. 예전 PNG 결과는 `python qa.py compact` 로 한 번에 줄일 수 있습니다.

## 기록 사이트

- `results/`가 바뀌어 main 에 push 되면 GitHub Actions 가 사이트를 다시 배포합니다 (`.github/workflows/qa.yml`).
- 같은 워크플로가 매일 03:17(한국 시간)에 웹게임을 새 커밋이 있을 때만 검사합니다.
- 결과에 들어가는 로그는 사용자 폴더 경로(`C:\Users\이름`)와 토큰을 가립니다. 그래도 **GitHub Pages 사이트는 공개**라는 점을 기억하세요(오류 메시지·파일 경로·스크린샷이 보임).

## 구조

```
qa.py                     명령줄 실행기
games.json                게임 목록·설정
gameqa/
  repo.py                 QA 사본 받기 (workspace/)
  static_checks.py        Unity 정적 검사
  unity.py                Unity 찾기·세이브 보호·컴파일/테스트/스모크/빌드
  unity_injected/         검사할 때 프로젝트에 잠깐 넣는 C# 실행기
  web.py                  웹게임 검사 (Playwright)
  report.py               result.json · index.json
site/                     기록 사이트 (정적 HTML/JS, 빌드 과정 없음)
results/                  실행 기록
```
