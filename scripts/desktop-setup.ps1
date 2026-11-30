# 다른 PC(데스크톱)로 로컬 작업 환경을 옮기는 설치 스크립트.  안내: docs/desktop-migration.md
#
# 모든 것이 '클로드코드' 폴더 하나 안에 들어간다:
#   클로드코드\
#     soccer-analyzer\        코드(이 저장소) + .venv + deploy.env
#     자료\soccer-analyzer\   video · models · balldata · analysis   (예전 PC의 Claude-Operations\artifacts\soccer-analyzer)
#     이사-묶음\              작업 메모 · 전역 지침 · 임시 작업 스크립트 · 받을 목록(manifest.json)
#
# 단계:
#   secrets  잠긴 묶음을 받아 암호로 푼다  ← 암호를 물으므로 사람이 터미널에서 직접 실행
#   data     영상·모델·학습 자료를 받는다 (약 6GB, 이어받기 가능)
#   env      파이썬 가상환경 + 프런트 패키지 설치
#   check    모델 읽기·영상 한 장 읽기 점검
# 예)  .\scripts\desktop-setup.ps1 -Code <이사 코드>                  전부
#      .\scripts\desktop-setup.ps1 -Code <이사 코드> -Stage secrets   암호 단계만
#      .\scripts\desktop-setup.ps1 -Stage data,env,check              나머지(이사 코드 필요 없음)
param(
  [string]$Code = '',
  [ValidateSet('secrets', 'data', 'env', 'check')][string[]]$Stage = @('secrets', 'data', 'env', 'check')
)
$ErrorActionPreference = 'Stop'
$Pub = 'https://pub-91dfb4a599d6436991b7b6cea01a7a69.r2.dev'
$Repo = Split-Path -Parent $PSScriptRoot
$Root = Split-Path -Parent $Repo
$Data = Join-Path $Root '자료\soccer-analyzer'
$Bundle = Join-Path $Root '이사-묶음'
$Tmp = Join-Path $Bundle '_받는중'
# 윈도우에 들어 있는 curl·tar를 쓴다 (Git의 tar는 zip을 못 풀고 C:\ 경로를 다르게 읽는다)
$Curl = Join-Path $env:SystemRoot 'System32\curl.exe'
$Tar = Join-Path $env:SystemRoot 'System32\tar.exe'

function Say($msg) { Write-Host "[이사] $msg" }
function Find-OpenSsl {
  $c = Get-Command openssl -ErrorAction SilentlyContinue
  if ($c) { return $c.Source }
  $git = Get-Command git -ErrorAction SilentlyContinue
  if ($git) {
    $base = Split-Path -Parent (Split-Path -Parent $git.Source)
    foreach ($p in @('mingw64\bin\openssl.exe', 'usr\bin\openssl.exe')) {
      $full = Join-Path $base $p
      if (Test-Path $full) { return $full }
    }
  }
  return $null
}
function Get-File($url, $dest, $size) {
  if ((Test-Path $dest) -and ((Get-Item $dest).Length -eq $size)) { Say "이미 있음: $(Split-Path -Leaf $dest)"; return }
  New-Item -ItemType Directory -Force (Split-Path -Parent $dest) | Out-Null
  Say ("받는 중: {0} ({1:N0} MB)" -f (Split-Path -Leaf $dest), ($size / 1MB))
  & $Curl -L --fail --retry 5 --retry-delay 3 -C - -o $dest $url
  if ($LASTEXITCODE -ne 0) { throw "내려받기 실패: $url" }
  if ((Get-Item $dest).Length -ne $size) { throw "크기가 다릅니다: $dest" }
}

Say "설치 위치: $Root"
if ((Split-Path -Leaf $Root) -ne '클로드코드') { Say "참고: 상위 폴더 이름이 '클로드코드'가 아닙니다. 그대로 진행합니다." }
if ($Root -match 'OneDrive') { Say "주의: 이 폴더는 OneDrive 동기화 폴더 안입니다. 6GB쯤 되는 자료가 동기화되니 OneDrive 밖(예: C:\클로드코드)을 권합니다." }

# 필요한 프로그램
$missing = @()
foreach ($t in @('git', 'node', 'npm')) { if (-not (Get-Command $t -ErrorAction SilentlyContinue)) { $missing += $t } }
foreach ($t in @($Curl, $Tar)) { if (-not (Test-Path $t)) { $missing += $t } }
$py = $null
if (Get-Command py -ErrorAction SilentlyContinue) { & py -3.11 --version *> $null; if ($LASTEXITCODE -eq 0) { $py = @('py', '-3.11') } }
if (-not $py) {
  $c = Get-Command python -ErrorAction SilentlyContinue
  if ($c -and ((& python --version 2>&1) -match '3\.11')) { $py = @('python') }
}
if (-not $py -and ($Stage -contains 'env')) { $missing += 'Python 3.11' }
$openssl = Find-OpenSsl
if (-not $openssl -and ($Stage -contains 'secrets')) { $missing += 'openssl (Git for Windows에 들어 있음)' }
if ($missing.Count) { Say ("없는 프로그램: " + ($missing -join ', ') + "  — 설치 후 다시 실행하세요 (winget: Git.Git, Python.Python.3.11, OpenJS.NodeJS.LTS)"); exit 2 }

New-Item -ItemType Directory -Force $Data, $Bundle, $Tmp | Out-Null

if ($Stage -contains 'secrets') {
  if (-not $Code) { throw "-Code <이사 코드>가 필요합니다 (예전 PC에서 안내받은 12글자)" }
  $enc = Join-Path $Tmp 'bundle.enc'
  $tar = Join-Path $Tmp 'bundle.tar'
  Say "잠긴 묶음을 받습니다"
  & $Curl -L --fail --retry 5 -o $enc "$Pub/handover/$Code/bundle.enc"
  if ($LASTEXITCODE -ne 0) { throw "잠긴 묶음을 받지 못했습니다. 이사 코드를 확인하세요." }
  Say "예전 PC에서 정한 암호를 입력하세요 (입력한 글자는 * 로 표시됩니다. 안 찍히면 한/영 키로 영문 입력으로 바꾸세요)"
  $sec = Read-Host -Prompt '암호' -AsSecureString
  $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)
  try { $env:SA_HANDOVER_PASS = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) }
  $rc = 1
  try { & $openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -in $enc -out $tar -pass env:SA_HANDOVER_PASS; $rc = $LASTEXITCODE }
  finally { Remove-Item Env:SA_HANDOVER_PASS -ErrorAction SilentlyContinue }
  if ($rc -ne 0) { Remove-Item $tar -ErrorAction SilentlyContinue; throw "암호가 맞지 않습니다. 다시 실행해 주세요." }
  & $Tar -xf $tar -C $Bundle
  if ($LASTEXITCODE -ne 0) { throw "묶음을 풀지 못했습니다" }
  Remove-Item $tar, $enc -Force
  $envSrc = Join-Path $Bundle 'deploy.env'
  $envDst = Join-Path $Repo 'deploy.env'
  if (Test-Path $envSrc) {
    if (Test-Path $envDst) { Say "deploy.env가 이미 있어 덮어쓰지 않았습니다 (새 파일은 이사-묶음\deploy.env)" }
    else { Move-Item $envSrc $envDst; Say "deploy.env를 코드 폴더에 두었습니다 (깃에 올라가지 않는 파일)" }
  }
  Say "묶음을 풀었습니다: $Bundle"
}

if ($Stage -contains 'data') {
  $mf = Join-Path $Bundle 'manifest.json'
  if (-not (Test-Path $mf)) { throw "받을 목록이 없습니다. 먼저 secrets 단계를 실행하세요: $mf" }
  $m = Get-Content -Raw -Encoding UTF8 $mf | ConvertFrom-Json
  foreach ($it in $m.items) {
    if ($it.unzip_to) {
      $dest = Join-Path $Data $it.unzip_to
      $mark = Join-Path $dest (".done-" + (Split-Path -Leaf $it.url))
      if (Test-Path $mark) { Say "이미 풀어 둠: $($it.unzip_to) ← $(Split-Path -Leaf $it.url)"; continue }
      $zip = Join-Path $Tmp (Split-Path -Leaf $it.url)
      Get-File $it.url $zip $it.size
      New-Item -ItemType Directory -Force $dest | Out-Null
      & $Tar -xf $zip -C $dest
      if ($LASTEXITCODE -ne 0) { throw "압축을 풀지 못했습니다: $zip" }
      Set-Content -Path $mark -Value (Get-Date -Format s)
      Remove-Item $zip -Force
    } else {
      Get-File $it.url (Join-Path $Data $it.save_as) $it.size
    }
  }
  Say "자료를 받았습니다: $Data"
}

if ($Stage -contains 'env') {
  $venv = Join-Path $Repo '.venv'
  $vpy = Join-Path $venv 'Scripts\python.exe'
  if (-not (Test-Path $vpy)) {
    Say "파이썬 가상환경을 만듭니다"
    if ($py.Count -gt 1) { & $py[0] $py[1] -m venv $venv } else { & $py[0] -m venv $venv }
    if ($LASTEXITCODE -ne 0) { throw "가상환경을 만들지 못했습니다" }
  }
  # 노트북에서 실제로 돌던 환경을 버전까지 그대로 옮긴다(--no-deps): 목록이 전체 패키지라 의존성을 다시 계산할 필요가 없고,
  # 다시 계산하면 runpod 등의 요구 버전 충돌로 설치가 멈춘다
  Say "파이썬 패키지를 설치합니다 (몇 분 걸립니다)"
  & $vpy -m pip install --upgrade pip --quiet
  & $vpy -m pip install -r (Join-Path $Repo 'scripts\desktop-requirements.txt') --no-deps --extra-index-url https://download.pytorch.org/whl/cpu
  if ($LASTEXITCODE -ne 0) { throw "파이썬 패키지 설치 실패" }
  Say "프런트 패키지를 설치합니다"
  Push-Location (Join-Path $Repo 'frontend')
  try { & npm ci; if ($LASTEXITCODE -ne 0) { throw "npm ci 실패" } } finally { Pop-Location }
}

if ($Stage -contains 'check') {
  $vpy = Join-Path $Repo '.venv\Scripts\python.exe'
  if (-not (Test-Path $vpy)) { throw "가상환경이 없습니다. env 단계를 먼저 실행하세요." }
  $env:PYTHONIOENCODING = 'utf-8'
  & $vpy (Join-Path $Repo 'scripts\desktop_check.py') $Data
  if ($LASTEXITCODE -ne 0) { throw "점검 실패 — 위 메시지를 확인하세요 (docs/desktop-migration.md의 '문제가 생기면')" }
}

if ((Test-Path $Tmp) -and -not (Get-ChildItem $Tmp -Force)) { Remove-Item $Tmp -Force }
Say "끝. 남은 일(메모 옮기기·로그인)은 docs/desktop-migration.md를 보세요."
