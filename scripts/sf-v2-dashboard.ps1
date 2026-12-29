# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

param(
    [int]$Port = 4318,
    [switch]$Web,
    [switch]$NoOpen,
    [switch]$Restart,
    [switch]$Rebuild
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$appDir = Join-Path $repoRoot "tools\sf\dashboard-app"

function Test-DashboardBuildNeeded {
    param([string]$AppRoot)
    $distIndex = Join-Path $AppRoot "dist\index.html"
    if (-not (Test-Path $distIndex)) { return $true }
    $distTime = (Get-Item $distIndex).LastWriteTimeUtc
    $watchPaths = @(
        (Join-Path $AppRoot "index.html"),
        (Join-Path $AppRoot "package.json"),
        (Join-Path $AppRoot "vite.config.ts")
    )
    foreach ($p in $watchPaths) {
        if ((Test-Path $p) -and ((Get-Item $p).LastWriteTimeUtc -gt $distTime)) { return $true }
    }
    $srcDir = Join-Path $AppRoot "src"
    if (Test-Path $srcDir) {
        $newer = Get-ChildItem -Path $srcDir -Recurse -File | Where-Object { $_.LastWriteTimeUtc -gt $distTime } | Select-Object -First 1
        if ($newer) { return $true }
    }
    return $false
}

Push-Location $repoRoot
try {
    if ($Restart) {
        # Stop previous desktop window for this repo's dashboard-app if open
        $electronProcs = Get-CimInstance Win32_Process -Filter "Name='electron.exe'" -ErrorAction SilentlyContinue
        foreach ($ep in $electronProcs) {
            if ($ep.CommandLine -like "*tools*sf*dashboard-app*") {
                Write-Host "Stopping previous Software Factory v2 Desktop window (PID $($ep.ProcessId))..."
                Stop-Process -Id $ep.ProcessId -Force -ErrorAction SilentlyContinue
            }
        }
        $listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
        foreach ($conn in $listeners) {
            $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($conn.OwningProcess)" -ErrorAction SilentlyContinue
            if ($proc -and $proc.CommandLine -like "*tools*sf*cli.ts*dashboard*") {
                Write-Host "Stopping previous Software Factory v2 Dashboard server (PID $($conn.OwningProcess))..."
                Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue
            }
        }
        Start-Sleep -Milliseconds 350
    }

    if (Test-Path (Join-Path $appDir "package.json")) {
        Push-Location $appDir
        try {
            if (-not (Test-Path (Join-Path $appDir "node_modules"))) {
                Write-Host "First-time setup: installing Software Factory v2 Desktop Dashboard dependencies..."
                & npm install --no-audit --no-fund
                if ($LASTEXITCODE -ne 0) { throw "npm install failed in tools\sf\dashboard-app" }
            }
            if (Test-Path (Join-Path $appDir "node_modules\esbuild\install.js")) {
                $esbuildPkg = Get-ChildItem -Path (Join-Path $appDir "node_modules\@esbuild") -Filter "esbuild.exe" -Recurse -ErrorAction SilentlyContinue | Select-Object -First 1
                if (-not $esbuildPkg) {
                    & node "node_modules\esbuild\install.js"
                }
            }
            if ($Rebuild -or (Test-DashboardBuildNeeded -AppRoot $appDir)) {
                Write-Host "Building Software Factory v2 Dashboard UI..."
                & npm run build
                if ($LASTEXITCODE -ne 0) { throw "Dashboard UI build failed." }
            }
            if (-not $Web) {
                & node "scripts\ensure-electron.mjs"
                if ($LASTEXITCODE -ne 0) { throw "Failed to prepare Electron binary." }
            }
        } finally {
            Pop-Location
        }
    }

    if ($Web) {
        $argsList = @("tools\sf\cli.ts", "dashboard", "--port", "$Port")
        if (-not $NoOpen) { $argsList += "--open" }
        & node @argsList
        return
    }

    $electronExe = Join-Path $appDir "node_modules\electron\dist\electron.exe"
    if (-not (Test-Path $electronExe)) {
        throw "Electron binary not found at $electronExe. Re-run with -Web to launch in browser."
    }

    $env:SF_DASHBOARD_PORT = "$Port"
    if ($Restart) { $env:SF_DASHBOARD_FORCE_SPAWN = "1" } else { Remove-Item Env:SF_DASHBOARD_FORCE_SPAWN -ErrorAction SilentlyContinue }
    $env:SF_NODE_BIN = (Get-Command node).Source

    Start-Process -FilePath $electronExe -ArgumentList "." -WorkingDirectory $appDir
    Write-Host "Software Factory v2 Desktop App launched (backend port $Port). Use -Web to open in browser instead."
} finally {
    Pop-Location
}
