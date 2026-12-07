# Copyright (c) Microsoft Corporation. All rights reserved.
# Phase 10 cleanup: remove local Windows Scheduled Tasks registered by install-autostart.ps1.
[CmdletBinding()]
param(
    [int]$Port = 4317,
    [switch]$StopServer
)

$ErrorActionPreference = 'Stop'
$TaskNames = @(
    'AndroidReleaseConsole-AutoStart',
    'AndroidReleaseConsole-WakeDrain'
)

$removed = @()
$notFound = @()

foreach ($name in $TaskNames) {
    $existing = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($existing) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        $removed += $name
    } else {
        $notFound += $name
    }
}

if ($StopServer) {
    $conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($conns) {
        foreach ($pidVal in ($conns.OwningProcess | Select-Object -Unique)) {
            Stop-Process -Id $pidVal -Force -ErrorAction SilentlyContinue
            Write-Host "Stopped Release Console daemon (PID $pidVal) on port $Port."
        }
    }
}

if ($removed.Count -gt 0) {
    Write-Host "Removed scheduled task(s): $($removed -join ', ')" -ForegroundColor Green
}
if ($notFound.Count -gt 0) {
    Write-Host "Already absent: $($notFound -join ', ')" -ForegroundColor DarkGray
}
