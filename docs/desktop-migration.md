# 다른 PC로 로컬 작업 환경 옮기기 (2026-11-30)

노트북에서 하던 로컬 작업(영상 분석, 공 모델, 임시 실험)을 데스크톱에서 이어 가기 위한 안내입니다.
서비스 자체(Vercel 프런트·백엔드, Neon DB, R2 영상)는 클라우드에 있어 옮길 것이 없습니다.

## 데스크톱에서 하는 일 (사람)

1. Claude 데스크톱 앱을 설치하고 로그인합니다.
2. 새 대화에 이렇게 말합니다.

   > 깃허브 dlehdwo85/soccer-analyzer 저장소를 바탕화면 `클로드코드` 폴더 안에 받아서, docs/desktop-migration.md 안내대로 설치해줘. 이사 코드는 ○○○○○○○○○○○○ 야.

3. 대화가 안내하면 터미널에 **암호를 한 번** 입력합니다(노트북에서 정한 암호).
4. 깃허브 로그인 등 로그인이 필요한 곳은 그때그때 한 번씩 합니다.

## 폴더 구성

모든 것이 `클로드코드` 폴더 하나에 들어갑니다. 바탕화면에 다른 폴더를 만들지 않습니다.

```
클로드코드\
  soccer-analyzer\        코드(이 저장소), .venv, deploy.env
  자료\soccer-analyzer\   video · models · balldata · analysis
  이사-묶음\              memory(작업 메모) · claude-global(전역 지침) · scratch-tools(임시 작업 스크립트) · manifest.json
```

`자료\soccer-analyzer`는 노트북의 `C:\Users\User\Claude-Operations\artifacts\soccer-analyzer`와 같은 내용입니다.

## 설치하는 대화(Claude)가 할 일

1. 필요한 프로그램 확인: Git, Python 3.11, Node(LTS). 없으면 사용자 승인을 받아 winget으로 설치합니다
   (`Git.Git`, `Python.Python.3.11`, `OpenJS.NodeJS.LTS`).
2. 받기:

   ```powershell
   $root = Join-Path ([Environment]::GetFolderPath('Desktop')) '클로드코드'
   New-Item -ItemType Directory -Force $root | Out-Null
   git clone https://github.com/dlehdwo85/soccer-analyzer.git (Join-Path $root 'soccer-analyzer')
   ```

   바탕화면이 OneDrive 동기화 폴더 안이면(경로에 `OneDrive`) 사용자에게 알리고 어디에 둘지 묻습니다. 자료가 6GB쯤 됩니다.
3. **암호 단계는 사용자가 터미널에서 직접 실행**해야 합니다(암호를 물어봅니다). 이 명령을 실행 단추가 붙도록 그대로 안내합니다.

   ```powershell
   powershell -ExecutionPolicy Bypass -File "$([Environment]::GetFolderPath('Desktop'))\클로드코드\soccer-analyzer\scripts\desktop-setup.ps1" -Code <이사 코드> -Stage secrets
   ```

4. 나머지는 대화가 실행합니다(자료 약 6GB, 이어받기 가능 — 오래 걸리면 뒤에서 돌립니다).

   ```powershell
   powershell -ExecutionPolicy Bypass -File "<클로드코드>\soccer-analyzer\scripts\desktop-setup.ps1" -Stage data,env,check
   ```

5. 작업 메모 옮기기: `이사-묶음\memory\`의 파일을 이 대화의 메모 폴더(시스템 안내에 적힌 memory 경로)에 복사합니다.
   `MEMORY.md`가 색인입니다. 메모에 적힌 예전 경로는 아래처럼 바꿔 읽고, 메모도 새 경로로 고칩니다.

   | 노트북 | 데스크톱 |
   |---|---|
   | `C:\Users\User\Desktop\soccer-analyzer` | `<클로드코드>\soccer-analyzer` |
   | `C:\Users\User\Claude-Operations\artifacts\soccer-analyzer` | `<클로드코드>\자료\soccer-analyzer` |
   | 세션 scratchpad의 `naming/`, `link/` 등 | `<클로드코드>\이사-묶음\scratch-tools\` (스크립트만, 큰 중간 자료는 다시 만듭니다) |

6. 전역 지침: `이사-묶음\claude-global\CLAUDE.md`를 `%USERPROFILE%\.claude\CLAUDE.md`로 둡니다. 이미 있으면 덮어쓰지 말고
   차이를 사용자에게 보여 줍니다. 그 지침의 `Claude-Operations` 경로·작업용 크롬 프로필은 노트북 기준이라 데스크톱에는 없습니다
   — 필요해질 때 사용자와 정합니다.
7. 로그인(사용자가 직접): `gh auth login`(깃허브 푸시용). Vercel·Neon·R2는 `deploy.env`로 충분합니다.
8. 점검 결과(`[점검] 모두 통과`)와 `backend`에서 `..\.venv\Scripts\python.exe -m pytest -q`(약 4분) 결과를 사용자에게 알립니다.

## 옮기지 않은 것

- 로그인 상태(Claude 앱, 깃허브, 작업용 크롬 프로필)와 이전 대화 내용. 대화 내용 대신 작업 메모가 넘어갑니다.
- 다른 프로젝트, 연결 도구(MCP) 설정, 노트북의 `Claude-Operations`에 있는 다른 자료.
- 다시 만들 수 있는 것: `.venv`, `node_modules`, 테스트용 로컬 DB, 실험 중간 결과(JSON·pkl).

## 문제가 생기면

- **영상·모델을 못 읽는다(한글 경로)**: `클로드코드`·`자료`가 한글이라 일부 라이브러리가 경로를 못 읽을 수 있습니다.
  점검에서 실패하면 사용자에게 알리고, 같은 구성을 영문 폴더(예: `C:\ClaudeCode`)로 옮길지 묻습니다. 스크립트는 폴더 이름과
  상관없이 저장소의 상위 폴더를 기준으로 동작합니다.
- **암호가 맞지 않는다**: secrets 단계만 다시 실행합니다.
- **내려받기가 끊겼다**: data 단계를 다시 실행하면 이어받습니다.
- **GPU가 있는 PC**: 기본은 CPU용 torch입니다. GPU를 쓰려면 사용자와 상의해 torch를 CUDA용으로 바꿉니다.

## 끝난 뒤

R2의 `handover/<이사 코드>/` 폴더(약 2GB)는 설치가 끝나면 필요 없습니다. 지우기 전에 사용자 승인을 받습니다.
