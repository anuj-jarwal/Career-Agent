# MongoDB for Career Agent.
#   .\mongodb connect   save and test your connection string
#   .\mongodb status    show the connection and how many records each collection holds
#   .\mongodb check     compare every record on both sides
#   .\mongodb sync      send waiting changes now
#   .\mongodb restore   fill a new, empty app from MongoDB
param([Parameter(Mandatory)][ValidateSet("connect", "status", "check", "sync", "restore")][string]$Command)
$ErrorActionPreference = "Stop"
$data = if ($env:CAREER_AGENT_DATA) { $env:CAREER_AGENT_DATA } else { Join-Path $env:LOCALAPPDATA "CareerAgent" }
$python = Join-Path $data "venv\Scripts\python.exe"
if (-not (Test-Path $python)) { throw "Start Career Agent once with .\start.ps1, then run this again." }
Push-Location (Join-Path (Split-Path -Parent $PSScriptRoot) "backend")
try { & $python -m app.mongo $Command } finally { Pop-Location }
exit $LASTEXITCODE
