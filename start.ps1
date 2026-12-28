# Starts Career Agent and opens it in your browser. The first start also installs what it needs.
#   .\start.ps1             start on http://localhost:8000
#   .\start.ps1 -Port 8010  use another port
#   .\start.ps1 -Update     reinstall packages and rebuild the dashboard after changing the code
param([int]$Port = 8000, [switch]$Update, [switch]$NoBrowser)
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$data = if ($env:CAREER_AGENT_DATA) { $env:CAREER_AGENT_DATA } else { Join-Path $env:LOCALAPPDATA "CareerAgent" }
$venv = Join-Path $data "venv"
$python = Join-Path $venv "Scripts\python.exe"
$requirements = Join-Path $root "backend\requirements.txt"
New-Item -ItemType Directory -Force $data | Out-Null

# 1. Python packages, kept outside the project so OneDrive does not sync them.
if (-not (Test-Path $python)) {
    Write-Host "Setting up Python (first start only)..."
    if (Get-Command py.exe -ErrorAction SilentlyContinue) { & py.exe -3 -m venv $venv }
    elseif (Get-Command python.exe -ErrorAction SilentlyContinue) { & python.exe -m venv $venv }
    if (-not (Test-Path $python)) { throw "Python 3.12 or newer is needed. Get it from https://www.python.org/downloads/ and run this again." }
    & $python -c "import sys; sys.exit(sys.version_info < (3, 12))"
    if ($LASTEXITCODE -ne 0) { throw "Python 3.12 or newer is needed. Remove $venv after updating Python, then run this again." }
}
$stamp = Join-Path $venv ".installed"
$want = (Get-FileHash $requirements).Hash
if ($Update -or -not (Test-Path $stamp) -or (Get-Content $stamp) -ne $want) {
    Write-Host "Installing Python packages..."
    & $python -m pip install --quiet --disable-pip-version-check -r $requirements
    if ($LASTEXITCODE -ne 0) { throw "The Python packages could not be installed." }
    Set-Content $stamp $want
}

# 2. The dashboard.
if ($Update -or -not (Test-Path (Join-Path $root "frontend\dist\index.html"))) {
    Write-Host "Building the dashboard..."
    & (Join-Path $root "scripts\build-frontend.ps1")
}

# 3. Keys and passwords are read from backend\.env, which git ignores. The first start creates it from the example.
$envFile = if ($env:CAREER_AGENT_ENV_FILE) { $env:CAREER_AGENT_ENV_FILE } else { Join-Path $root "backend\.env" }
if (-not (Test-Path $envFile)) {
    Copy-Item (Join-Path $root "backend\.env.example") $envFile
    Write-Host "Created $envFile. Put your NVIDIA API key in it and start again, or add the key in the app under Settings."
}

# 4. Run. Only this computer can reach the app.
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) {
    throw "Port $Port is already in use. If Career Agent is already running, open http://localhost:$Port. Otherwise start with -Port 8010."
}
$url = "http://localhost:$Port"
$env:PUBLIC_BASE_URL = $url
if (-not $NoBrowser) {
    # Check 127.0.0.1: Windows tries IPv6 first for "localhost", which takes longer than the time limit.
    Start-Job -ArgumentList $url, "http://127.0.0.1:$Port/api/auth/state" -ScriptBlock {
        param($url, $check)
        foreach ($i in 1..60) {
            try { Invoke-WebRequest $check -UseBasicParsing -TimeoutSec 2 | Out-Null; Start-Process $url; break } catch { Start-Sleep -Milliseconds 500 }
        }
    } | Out-Null
}
Write-Host "Career Agent runs at $url. Keep this window open; press Ctrl+C to stop."
Push-Location (Join-Path $root "backend")
try { & $python -m uvicorn app.main:app --host 127.0.0.1 --port $Port --no-access-log } finally { Pop-Location }
