# Copyright (c) Microsoft Corporation. All rights reserved.
# Ensure the Release Console daemon is running on :4317 and trigger a due-slot Auto-Drain tick.
# Invoked by the `AndroidReleaseConsole-WakeDrain` scheduled task (07:00-19:00/2h) with WakeToRun.
[CmdletBinding()]
param(
    [int]$Port = 4317
)

$ErrorActionPreference = 'Stop'
$ReleaseAgentRoot = Split-Path -Parent $PSScriptRoot
$ServerScript = Join-Path $ReleaseAgentRoot 'console\src\server.mjs'
$VenvPython = Join-Path $ReleaseAgentRoot '.venv\Scripts\python.exe'
$LogDir = Join-Path (Split-Path -Parent $ReleaseAgentRoot) '.release-runs'
New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
$LogFile = Join-Path $LogDir 'autostart.log'

function Write-Log([string]$Message) {
    $ts = (Get-Date).ToString('yyyy-MM-ddTHH:mm:ssK')
    Add-Content -Path $LogFile -Value "[$ts] $Message" -ErrorAction SilentlyContinue
}

function Test-ConsoleListening([int]$TargetPort) {
    try {
        $conn = Get-NetTCPConnection -LocalPort $TargetPort -State Listen -ErrorAction SilentlyContinue
        return [bool]$conn
    } catch {
        return $false
    }
}

try {
    if (Test-Path $VenvPython) {
        $env:RELEASE_AGENT_PYTHON = $VenvPython
    }

    if (-not (Test-ConsoleListening -TargetPort $Port)) {
        Write-Log "Port $Port not listening; starting Release Console daemon ($ServerScript)..."
        $nodePath = (Get-Command node -ErrorAction Stop).Source
        Start-Process -FilePath $nodePath `
            -ArgumentList "`"$ServerScript`"" `
            -WorkingDirectory $ReleaseAgentRoot `
            -WindowStyle Hidden

        $deadline = (Get-Date).AddSeconds(30)
        while ((Get-Date) -lt $deadline) {
            Start-Sleep -Milliseconds 500
            if (Test-ConsoleListening -TargetPort $Port) {
                break
            }
        }
        if (-not (Test-ConsoleListening -TargetPort $Port)) {
            Write-Log "ERROR: Release Console failed to bind port $Port within 30s."
            exit 1
        }
        # Allow warm Python console-rpc worker a moment to finish startup ping
        Start-Sleep -Seconds 3
        Write-Log "Release Console daemon started on port $Port."
    }

    $TokenFile = Join-Path $LogDir '.console-auth.token'
    $ReqHeaders = @{}
    if (Test-Path $TokenFile) {
        $tok = (Get-Content -Path $TokenFile -Raw -ErrorAction SilentlyContinue).Trim()
        if ($tok) {
            $ReqHeaders['X-Release-Console-Token'] = $tok
        }
    }
    $resp = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/api/releases/scheduler/tick" -Headers $ReqHeaders -TimeoutSec 840
    $ran = [bool]$resp.ran
    $slot = $resp.slot
    $count = if ($resp.drainedReleases) { @($resp.drainedReleases).Count } else { 0 }
    Write-Log "Scheduler tick completed: ran=$ran slot=$slot drainedReleases=$count nextSlot=$($resp.scheduler.nextSlot)"
} catch {
    Write-Log "ERROR: $($_.Exception.Message)"
    exit 1
}
