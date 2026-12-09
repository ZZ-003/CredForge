param(
  [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$Venv = Join-Path $env:LOCALAPPDATA "CredForgeBuildVenv"
$UseUv = $false
$BuildPython = $null

function Invoke-Native {
  param(
    [Parameter(Mandatory=$true)][string]$FilePath,
    [Parameter(ValueFromRemainingArguments=$true)][string[]]$Arguments
  )
  & $FilePath @Arguments
  if ($LASTEXITCODE -ne 0) {
    throw ("Command failed with exit code {0}: {1} {2}" -f $LASTEXITCODE, $FilePath, ($Arguments -join " "))
  }
}

if (-not $SkipInstall) {
  $Uv = Get-Command uv -ErrorAction SilentlyContinue
  if ($Uv) {
    Invoke-Native "uv" "sync"
    Invoke-Native "uv" "pip" "install" "pyinstaller>=6.0"
    $UseUv = $true
  } else {
    Write-Host "uv not found on Windows PATH; creating a build venv with Windows Python..."
    if (-not (Test-Path $Venv)) {
      Invoke-Native "py" "-3.10" "-m" "venv" $Venv
    }
    $Python = Join-Path $Venv "Scripts\python.exe"
    Invoke-Native $Python "-m" "ensurepip" "--upgrade"
    Invoke-Native $Python "-m" "pip" "install" "--upgrade" "pip" "setuptools" "wheel"
    Invoke-Native $Python "-m" "pip" "install" "-e" "."
    Invoke-Native $Python "-m" "pip" "install" "pyinstaller>=6.0"
    $BuildPython = $Python
  }
} else {
  $Uv = Get-Command uv -ErrorAction SilentlyContinue
  if ($Uv) {
    $UseUv = $true
  } elseif (Test-Path (Join-Path $Venv "Scripts\python.exe")) {
    $Python = Join-Path $Venv "Scripts\python.exe"
    $BuildPython = $Python
  } else {
    throw "SkipInstall was set, but neither uv nor $Venv exists."
  }
}

if ($UseUv) {
  Invoke-Native "uv" "run" "pyinstaller" "packaging/credforge-web.spec" "--clean" "--noconfirm"
} else {
  Invoke-Native $BuildPython "-m" "PyInstaller" "packaging/credforge-web.spec" "--clean" "--noconfirm"
}

$Dist = Join-Path $Root "dist\CredForge"
New-Item -ItemType Directory -Force -Path (Join-Path $Dist "memory") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $Dist "web_data") | Out-Null

$EnvExample = Join-Path $Dist ".env.example"
@"
# Copy this file to .env and fill in the values before Live audits.
ZHOULIU1_API_KEY=

# Optional web login override.
CREDPROBE_WEB_USER=admin
CREDPROBE_WEB_PASSWORD=admin123
CREDPROBE_WEB_SECRET=replace-with-a-random-secret
"@ | Set-Content -Encoding UTF8 $EnvExample

$RuntimeSetup = Join-Path $Dist "Setup-Optional-Runtime.ps1"
@"
`$ErrorActionPreference = "Stop"
`$Root = Split-Path -Parent `$MyInvocation.MyCommand.Path
Set-Location `$Root

Write-Host "Checking optional Live-audit runtime..."

`$Docker = Get-Command docker -ErrorAction SilentlyContinue
if (-not `$Docker) {
  Write-Host "Docker CLI was not found."
  `$Winget = Get-Command winget -ErrorAction SilentlyContinue
  if (`$Winget) {
    Write-Host "Installing Docker Desktop with winget. This may require administrator approval."
    winget install -e --id Docker.DockerDesktop
  } else {
    Write-Host "Please install Docker Desktop manually: https://www.docker.com/products/docker-desktop/"
    exit 1
  }
}

docker info | Out-Null
`$ImageExists = docker image inspect argus_runtime:0.2.0 2>`$null
if (-not `$ImageExists) {
  Write-Host "Building argus_runtime:0.2.0..."
  docker build -t argus_runtime:0.2.0 runtime_build
} else {
  Write-Host "Docker image argus_runtime:0.2.0 already exists."
}

if (-not (Test-Path ".env")) {
  Copy-Item ".env.example" ".env"
  Write-Host "Created .env from .env.example. Fill ZHOULIU1_API_KEY before Live audits."
}

Write-Host "Optional runtime setup complete."
"@ | Set-Content -Encoding UTF8 $RuntimeSetup

$RunReadme = Join-Path $Dist "README-WINDOWS.txt"
@"
CredForge Windows Package
=============================

Start:
  Double-click CredForge.exe
  The app opens http://127.0.0.1:8000 in your browser.

Distribution:
  Keep and distribute the whole dist\CredForge folder.
  CredForge.exe depends on the files beside it.

Default login:
  admin / admin123

Before Live audits:
  1. Copy .env.example to .env
  2. Fill ZHOULIU1_API_KEY or adjust config\config.toml
  3. Start Docker Desktop
  4. Ensure Docker image argus_runtime:0.2.0 exists
     Optional helper: right-click Setup-Optional-Runtime.ps1 and Run with PowerShell

Build Docker runtime image if needed:
  cd runtime_build
  docker build -t argus_runtime:0.2.0 .

Data directories:
  web_data\  uploaded files, audit jobs, datasets, reports
  memory\    validation templates
  config\    model, proxy, sandbox settings

Troubleshooting:
  - If port 8000 is occupied, run from PowerShell:
      `$env:CREDPROBE_WEB_PORT=8010; .\CredForge.exe
  - If the browser does not open, visit http://127.0.0.1:8000 manually.
  - Demo audits do not require Docker. Live audits require Docker and model API access.
"@ | Set-Content -Encoding UTF8 $RunReadme

$Exe = Join-Path $Dist "CredForge.exe"
if (-not (Test-Path $Exe)) {
  throw "PyInstaller finished without producing $Exe"
}

Write-Host ""
Write-Host "Build complete:"
Write-Host "  $Exe"
Write-Host "  Distribute the whole $Dist folder, not only the exe file."
Write-Host ""
Write-Host "Runtime requirements for Live audits:"
Write-Host "  1. Docker Desktop is running"
Write-Host "  2. Docker image argus_runtime:0.2.0 exists"
Write-Host "  3. .env contains the configured model API key"
Write-Host ""
