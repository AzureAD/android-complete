# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

param(
    [int]$Port = 4318,
    [switch]$NoOpen,
    [switch]$Restart
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot
try {
    if ($Restart) {
        $listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        foreach ($conn in $listeners) {
            $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($conn.OwningProcess)" -ErrorAction SilentlyContinue
            if ($proc -and $proc.CommandLine -like "*tools*sf*cli.ts*dashboard*") {
                Write-Host "Stopping previous Software Factory v2 Dashboard (PID $($conn.OwningProcess))..."
                Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue
                Start-Sleep -Milliseconds 300
            }
        }
    }
    $argsList = @("tools\sf\cli.ts", "dashboard", "--port", "$Port")
    if (-not $NoOpen) { $argsList += "--open" }
    & node @argsList
} finally {
    Pop-Location
}
