# Copyright (c) Microsoft Corporation. All rights reserved.
# One-time setup: register Windows Task Scheduler tasks so the Release Console daemon
# starts automatically at logon and wakes from Modern Standby on the 07:00-19:00/2h drain schedule.
[CmdletBinding()]
param(
    [int]$Port = 4317,
    [string[]]$Slots = @('07:00', '09:00', '11:00', '13:00', '15:00', '17:00', '19:00'),
    [switch]$StartNow
)

$ErrorActionPreference = 'Stop'
$ReleaseAgentRoot = Split-Path -Parent $PSScriptRoot
$ServerScript = Join-Path $ReleaseAgentRoot 'console\src\server.mjs'
$WakeDrainScript = Join-Path $PSScriptRoot 'wake-drain.ps1'
$VenvPython = Join-Path $ReleaseAgentRoot '.venv\Scripts\python.exe'
$NodePath = (Get-Command node -ErrorAction Stop).Source

$AutoStartTaskName = 'AndroidReleaseConsole-AutoStart'
$WakeDrainTaskName = 'AndroidReleaseConsole-WakeDrain'

if (-not (Test-Path $ServerScript)) {
    throw "Cannot find server script at $ServerScript"
}
if (-not (Test-Path $WakeDrainScript)) {
    throw "Cannot find wake-drain script at $WakeDrainScript"
}

$currentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

# 1. At-Logon daemon task (starts Release Console hidden so http://localhost:4317 is always ready)
$autoStartCmd = "& { if (Test-Path '$VenvPython') { `$env:RELEASE_AGENT_PYTHON = '$VenvPython' }; & '$NodePath' '$ServerScript' }"
$autoStartAction = New-ScheduledTaskAction `
    -Execute 'powershell.exe' `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command `"$autoStartCmd`"" `
    -WorkingDirectory $ReleaseAgentRoot

$logonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $currentUser
$autoStartSettings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $AutoStartTaskName `
    -Description 'Auto-starts the Android Release Console local server (http://localhost:4317) at user logon.' `
    -Action $autoStartAction `
    -Trigger $logonTrigger `
    -Settings $autoStartSettings `
    -Force | Out-Null

# 2. Scheduled Wake-Drain task (wakes from Modern Standby at each 07:00-19:00/2h slot and ticks the scheduler)
$wakeTriggers = @()
foreach ($slot in $Slots) {
    $wakeTriggers += New-ScheduledTaskTrigger -Daily -At $slot
}

$wakeAction = New-ScheduledTaskAction `
    -Execute 'powershell.exe' `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$WakeDrainScript`" -Port $Port" `
    -WorkingDirectory $ReleaseAgentRoot

$wakeSettings = New-ScheduledTaskSettingsSet `
    -WakeToRun `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 15) `
    -MultipleInstances IgnoreNew

Register-ScheduledTask `
    -TaskName $WakeDrainTaskName `
    -Description 'Wakes the machine if idle/Modern Standby and triggers the Android Release Console scheduled drain (07:00-19:00/2h).' `
    -Action $wakeAction `
    -Trigger $wakeTriggers `
    -Settings $wakeSettings `
    -Force | Out-Null

# 3. Enable Windows Allow Wake Timers on AC power so Modern Standby honors WakeToRun
try {
    & powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1 | Out-Null
    & powercfg /setactive SCHEME_CURRENT | Out-Null
} catch {
    Write-Warning "Could not enable AC wake timers via powercfg: $($_.Exception.Message)"
}

Write-Host "Registered scheduled tasks for ${currentUser}:" -ForegroundColor Green
Write-Host "  1. $AutoStartTaskName (AtLogOn -> http://localhost:$Port)"
Write-Host "  2. $WakeDrainTaskName (Daily at $($Slots -join ', ') with WakeToRun; AC wake timers enabled)"
Write-Host "To remove later (Phase 10 cleanup), run:"
Write-Host "  powershell -ExecutionPolicy Bypass -File `"$(Join-Path $PSScriptRoot 'uninstall-autostart.ps1')`""

if ($StartNow) {
    & $WakeDrainScript -Port $Port
}
