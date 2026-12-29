# Copyright (c) Microsoft Corporation. All rights reserved.
# Phase 8 cleanup: remove local Windows Scheduled Tasks registered by install-autostart.ps1.
[CmdletBinding()]
param(
    [int]$Port = 4317,
    [switch]$StopServer,
    [string]$RunsRoot = '',
    [string]$IgnoreRelease = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$ReleaseAgentRoot = Split-Path -Parent $PSScriptRoot
$EffectiveRunsRoot = if ($RunsRoot) { $RunsRoot } else { Join-Path (Split-Path -Parent $ReleaseAgentRoot) '.release-runs' }

if (-not $Force -and (Test-Path $EffectiveRunsRoot)) {
    $activeReleases = @()
    foreach ($dir in (Get-ChildItem -Path $EffectiveRunsRoot -Directory -ErrorAction SilentlyContinue)) {
        if ($IgnoreRelease -and $dir.Name -eq $IgnoreRelease) { continue }
        $stateFile = Join-Path $dir.FullName 'release-state.json'
        if (-not (Test-Path $stateFile)) { continue }
        try {
            $stateObj = Get-Content -Path $stateFile -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($null -ne $stateObj.cancellation -or $null -ne $stateObj.halt) { continue }
            $readyForTeardown = $false
            if ($null -ne $stateObj.steps) {
                $doneKeys = @('cleanup.remove_local_autostart', 'partner.final_notice')
                $targets = @($stateObj.targets)
                if (($targets.Count -eq 1) -and ($targets[0] -eq 'sdk')) {
                    $doneKeys += 'sdk_hotfix_publish.verify_publication'
                }
                foreach ($k in $doneKeys) {
                    $prop = $stateObj.steps.PSObject.Properties[$k]
                    if (($null -ne $prop) -and ($null -ne $prop.Value) -and ($prop.Value.status -in @('done', 'skipped'))) {
                        $readyForTeardown = $true
                        break
                    }
                }
            }
            if (-not $readyForTeardown) {
                $activeReleases += [string]($stateObj.release_id)
            }
        } catch {
            continue
        }
    }
    if ($activeReleases.Count -gt 0) {
        Write-Warning ("Refusing to remove shared scheduled tasks because other active release(s) are still in progress: " + ($activeReleases -join ', ') + ". Pass -Force (or -IgnoreRelease <this-release-id> once all others finish) to override.")
        exit 1
    }
}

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
