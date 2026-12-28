# Builds the dashboard. node_modules stays outside the project folder, so OneDrive never syncs it.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$data = if ($env:CAREER_AGENT_DATA) { $env:CAREER_AGENT_DATA } else { Join-Path $env:LOCALAPPDATA "CareerAgent" }
$source = Join-Path $root "frontend"
$work = Join-Path $data "build\frontend"

if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) { throw "Node.js is not installed. Get it from https://nodejs.org and run this again." }
New-Item -ItemType Directory -Force $work | Out-Null

# Mirror the sources. Robocopy exit codes below 8 mean success.
robocopy $source $work /MIR /XD node_modules dist /XF .installed /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "The dashboard sources could not be copied." }

Push-Location $work
try {
    # Install only when the lock file changed since the last install.
    $lock = (Get-FileHash "package-lock.json").Hash
    $stamp = Join-Path $work ".installed"
    if (-not (Test-Path "node_modules") -or -not (Test-Path $stamp) -or (Get-Content $stamp) -ne $lock) {
        & npm.cmd ci --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) { throw "The dashboard packages could not be installed." }
        Set-Content $stamp $lock
    }
    & npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw "The dashboard could not be built." }
} finally { Pop-Location }

robocopy (Join-Path $work "dist") (Join-Path $source "dist") /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "The built dashboard could not be copied back." }
$global:LASTEXITCODE = 0
Write-Host "Dashboard built."
