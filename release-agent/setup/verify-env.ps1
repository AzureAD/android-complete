# Copyright (c) Microsoft Corporation. All rights reserved.
<#
.SYNOPSIS
  Hermetic corporate environment setup & verification for Android Release Console.
  Provisions an isolated Python `.venv` pinned via `requirements.lock` and verifies
  Node.js >= 20, Copilot Agency CLI, Azure CLI, and GitHub CLI.
#>
[CmdletBinding()]
param(
  [switch]$CheckOnly,
  [switch]$Dev
)

$ErrorActionPreference = 'Stop'
$ReleaseAgentRoot = Split-Path -Parent $PSScriptRoot
$VenvDir = Join-Path $ReleaseAgentRoot '.venv'
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
$LockFile = Join-Path $ReleaseAgentRoot ($(if ($Dev) { 'requirements-dev.lock' } else { 'requirements.lock' }))

Write-Host "== Android Release Console - Hermetic Environment Check ==" -ForegroundColor Cyan

# 1. Python >= 3.10 (prefer 3.12)
$SysPython = Get-Command python -ErrorAction SilentlyContinue
if (-not $SysPython) {
  throw "Python 3.10+ is required on PATH. Install Python 3.12 via: winget install Python.Python.3.12"
}
$PyVer = & $SysPython.Source -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')"
Write-Host "  [OK] Host Python: $PyVer ($($SysPython.Source))" -ForegroundColor Green

if (-not $CheckOnly) {
  if (-not (Test-Path $VenvPython)) {
    Write-Host "  [..] Creating isolated virtual environment at $VenvDir ..." -ForegroundColor Yellow
    & $SysPython.Source -m venv $VenvDir
  }
  Write-Host "  [..] Syncing pinned dependencies from $(Split-Path -Leaf $LockFile) ..." -ForegroundColor Yellow
  & $VenvPython -m pip install --quiet --disable-pip-version-check -r $LockFile
  Write-Host "  [OK] Hermetic Python environment synced ($VenvPython)" -ForegroundColor Green
}

# 2. Node.js >= 20 (zero npm runtime dependencies)
$NodeCmd = Get-Command node -ErrorAction SilentlyContinue
if (-not $NodeCmd) {
  throw "Node.js >= 20 is required on PATH. Install via: winget install OpenJS.NodeJS.LTS"
}
$NodeVer = (& $NodeCmd.Source --version).Trim()
$NodeMajor = [int](($NodeVer -replace '^v', '').Split('.')[0])
if ($NodeMajor -lt 20) {
  throw "Node.js >= 20 is required (found $NodeVer)."
}
Write-Host "  [OK] Node.js: $NodeVer (zero-dependency console runtime)" -ForegroundColor Green

# 3. Copilot Agency CLI
$AgencyCandidates = @(
  $env:RELEASE_AGENT_AGENCY_EXE,
  (Join-Path $env:APPDATA 'agency\CurrentVersion\agency.exe'),
  (Get-Command agency -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source)
) | Where-Object { $_ -and (Test-Path $_) }

if ($AgencyCandidates.Count -gt 0) {
  $AgencyExe = $AgencyCandidates[0]
  $AgencyVer = (& $AgencyExe --version 2>$null | Select-Object -First 1)
  Write-Host "  [OK] Copilot Agency CLI: $AgencyVer" -ForegroundColor Green
} else {
  Write-Host "  [WARN] Copilot Agency CLI not found (install from https://aka.ms/agency)" -ForegroundColor Yellow
}

# 4. Azure CLI & GitHub CLI
foreach ($CliName in @('az', 'gh')) {
  $Cmd = Get-Command $CliName -ErrorAction SilentlyContinue
  if ($Cmd) {
    Write-Host "  [OK] $CliName CLI available ($($Cmd.Source))" -ForegroundColor Green
  } else {
    Write-Host "  [WARN] $CliName CLI not found on PATH" -ForegroundColor Yellow
  }
}

Write-Host "`nReady! Start the Release Console PWA anytime via: .\start-console.cmd" -ForegroundColor Cyan
