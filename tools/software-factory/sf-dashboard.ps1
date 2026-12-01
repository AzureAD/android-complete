# Copyright (c) Microsoft Corporation. All rights reserved.
[CmdletBinding()]
param(
    [Nullable[int]]$Port = $null,
    [switch]$NoOpen,
    [switch]$Rebuild,
    [switch]$Stop
)

$ErrorActionPreference = 'Stop'

function Get-NormalizedPath {
    param([string]$PathValue)
    if ([string]::IsNullOrWhiteSpace($PathValue)) { return $null }
    $trimmed = $PathValue.Trim()
    if ($trimmed.StartsWith('\\?\')) {
        $trimmed = $trimmed.Substring(4)
    }
    try {
        return [System.IO.Path]::GetFullPath($trimmed)
    } catch {
        return $null
    }
}

function Split-CommandLineArgs {
    param([string]$CommandLine)
    $result = New-Object System.Collections.Generic.List[string]
    if ([string]::IsNullOrWhiteSpace($CommandLine)) { return $result }
    $current = New-Object System.Text.StringBuilder
    $inQuotes = $false
    $quoteChar = [char]0
    $hasToken = $false
    for ($i = 0; $i -lt $CommandLine.Length; $i++) {
        $ch = $CommandLine[$i]
        if ($inQuotes) {
            if ($ch -eq $quoteChar) {
                $inQuotes = $false
            } else {
                $null = $current.Append($ch)
            }
        } elseif ($ch -eq '"' -or $ch -eq "'") {
            $inQuotes = $true
            $quoteChar = $ch
            $hasToken = $true
        } elseif ([char]::IsWhiteSpace($ch)) {
            if ($hasToken) {
                $result.Add($current.ToString())
                $null = $current.Clear()
                $hasToken = $false
            }
        } else {
            $null = $current.Append($ch)
            $hasToken = $true
        }
    }
    if ($hasToken) {
        $result.Add($current.ToString())
    }
    return $result
}

function Test-IsCheckoutServerCommand {
    param(
        [string]$CommandLine,
        [string]$ExpectedCliPath,
        [bool]$IsWindowsHost
    )
    $tokens = Split-CommandLineArgs -CommandLine $CommandLine
    if ($tokens.Count -lt 3) { return $false }
    $comparison = if ($IsWindowsHost) { [System.StringComparison]::OrdinalIgnoreCase } else { [System.StringComparison]::Ordinal }
    for ($i = 1; $i -lt ($tokens.Count - 1); $i++) {
        $token = $tokens[$i]
        if (-not [System.IO.Path]::IsPathRooted($token)) { continue }
        $normalized = Get-NormalizedPath -PathValue $token
        if ($null -ne $normalized -and [string]::Equals($normalized, $ExpectedCliPath, $comparison) -and $tokens[$i + 1] -ceq 'serve') {
            return $true
        }
    }
    return $false
}

function Get-CheckoutServerProcessIds {
    param(
        [string]$ExpectedCliPath,
        [bool]$IsWindowsHost
    )
    $matched = New-Object System.Collections.Generic.List[int]
    if ($IsWindowsHost) {
        $procs = @(Get-CimInstance Win32_Process -Filter "Name = 'node.exe'" -ErrorAction SilentlyContinue)
        foreach ($proc in $procs) {
            if ($null -eq $proc -or $null -eq $proc.CommandLine) { continue }
            $procId = [int]$proc.ProcessId
            if ($procId -eq $PID) { continue }
            if (Test-IsCheckoutServerCommand -CommandLine $proc.CommandLine -ExpectedCliPath $ExpectedCliPath -IsWindowsHost $true) {
                $matched.Add($procId)
            }
        }
    } else {
        $psLines = @(& ps -eo pid=,args= 2>$null)
        foreach ($line in $psLines) {
            if ($line -match '^\s*(\d+)\s+(.+)$') {
                $procId = [int]$Matches[1]
                $cmdLine = $Matches[2]
                if ($procId -eq $PID) { continue }
                if ($cmdLine -match '(^|[\\/])node(\s|$)' -and (Test-IsCheckoutServerCommand -CommandLine $cmdLine -ExpectedCliPath $ExpectedCliPath -IsWindowsHost $false)) {
                    $matched.Add($procId)
                }
            }
        }
    }
    return $matched.ToArray()
}

if ($null -ne $Port -and ($Port -lt 0 -or $Port -gt 65535)) {
    throw "Port must be between 0 and 65535. Received: $Port"
}

$nodeCmd = Get-Command node -ErrorAction SilentlyContinue
if ($null -eq $nodeCmd) {
    throw 'Software Factory requires Node.js 24+. Run .\tools\software-factory\install.ps1 (which automatically installs Node.js 24+ via winget) or install manually with: winget install --id OpenJS.NodeJS.LTS --exact'
}
$nodeVersionLines = @(& $nodeCmd.Source --version 2>$null)
$nodeVersion = if ($nodeVersionLines.Count -gt 0) { ([string]$nodeVersionLines[0]).Trim() } else { $null }
$majorVersion = 0
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($nodeVersion) -or -not ($nodeVersion -match '^v(\d+)\.') -or -not [int]::TryParse($Matches[1], [ref]$majorVersion) -or $majorVersion -lt 24) {
    throw "Software Factory requires Node.js 24+. Found '$nodeVersion'. Run .\tools\software-factory\install.ps1 (which automatically installs Node.js 24+ via winget) or install manually with: winget install --id OpenJS.NodeJS.LTS --exact"
}

$isWindowsHost = [System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT
$factoryRoot = Get-NormalizedPath -PathValue (Resolve-Path -LiteralPath $PSScriptRoot).Path
$cli = Get-NormalizedPath -PathValue (Join-Path $factoryRoot 'cli.ts')
$installScript = Join-Path $factoryRoot 'install.ps1'
$coreNodeModules = Join-Path $factoryRoot 'node_modules'
$webRoot = Join-Path $factoryRoot 'web'
$webPackageJson = Join-Path $webRoot 'package.json'
$webNodeModules = Join-Path $webRoot 'node_modules'
$webDistIndex = Join-Path (Join-Path $webRoot 'dist') 'index.html'

if ($Stop) {
    $targetPids = @(Get-CheckoutServerProcessIds -ExpectedCliPath $cli -IsWindowsHost $isWindowsHost)
    if ($targetPids.Count -eq 0) {
        Write-Host 'No Software Factory dashboard server is running for this checkout.'
        return
    }
    $stoppedPids = New-Object System.Collections.Generic.List[int]
    foreach ($targetPid in $targetPids) {
        try {
            Stop-Process -Id $targetPid -ErrorAction Stop
            $stoppedPids.Add($targetPid)
        } catch {
            if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) {
                $stoppedPids.Add($targetPid)
            } else {
                throw
            }
        }
    }
    Write-Host "Stopped Software Factory dashboard server (PID: $($stoppedPids -join ', '))."
    return
}

if (-not (Test-Path -LiteralPath $cli)) {
    throw "Software Factory CLI not found at '$cli'."
}

if (-not (Test-Path -LiteralPath $coreNodeModules)) {
    Write-Host '[sf-dashboard] First run detected (core dependencies missing). Running install.ps1 -WebUI -NoProfile...'
    & $installScript -WebUI -NoProfile
    if ($LASTEXITCODE -ne 0) {
        throw 'Software Factory bootstrap failed.'
    }
} elseif ($Rebuild -or -not (Test-Path -LiteralPath $webDistIndex)) {
    if (-not (Test-Path -LiteralPath $webPackageJson)) {
        throw 'Optional Software Factory Web UI package (web/package.json) is not present in this checkout.'
    }
    if (-not (Test-Path -LiteralPath $webNodeModules)) {
        Write-Host '[sf-dashboard] Installing Software Factory Web UI dependencies...'
        & npm --prefix $webRoot ci --include=optional --include=dev --no-audit --no-fund
        if ($LASTEXITCODE -ne 0) {
            throw 'Optional UI dependency installation failed.'
        }
    }
    Write-Host '[sf-dashboard] Building Software Factory Web UI...'
    & npm --prefix $webRoot run build
    if ($LASTEXITCODE -ne 0) {
        throw 'Optional UI build failed.'
    }
    if (-not (Test-Path -LiteralPath $webDistIndex)) {
        throw "Software Factory Web UI build did not produce '$webDistIndex'."
    }
}

$argParts = New-Object System.Collections.Generic.List[string]
$argParts.Add('"' + ($cli -replace '"', '\"') + '"')
$argParts.Add('serve')
if ($null -ne $Port) {
    $argParts.Add('--port')
    $argParts.Add([string]$Port)
}

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $nodeCmd.Source
$psi.Arguments = ($argParts -join ' ')
$psi.WorkingDirectory = $factoryRoot
$psi.UseShellExecute = $false
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $false

$proc = New-Object System.Diagnostics.Process
$proc.StartInfo = $psi

$browserOpened = $false
$started = $false

try {
    if (-not $proc.Start()) {
        throw 'Failed to start Software Factory dashboard process.'
    }
    $started = $true

    $readTask = $proc.StandardOutput.ReadLineAsync()
    while ($true) {
        if ($readTask.Wait(150)) {
            $line = $readTask.Result
            if ($null -eq $line) {
                break
            }
            Write-Host $line
            if (-not $browserOpened -and $line -match '^\s*Software Factory:\s*(\S+)\s*$') {
                $candidateUrl = $Matches[1].Trim()
                if ($candidateUrl -match '^http://127\.0\.0\.1:\d+/?$') {
                    if (-not $NoOpen) {
                        Start-Process $candidateUrl
                    }
                    $browserOpened = $true
                } else {
                    throw "Refusing to open unexpected URL from Software Factory server: $candidateUrl"
                }
            }
            $readTask = $proc.StandardOutput.ReadLineAsync()
        } elseif ($proc.HasExited) {
            if ($readTask.Wait(500) -and $null -ne $readTask.Result) {
                Write-Host $readTask.Result
            }
            while ($null -ne ($remaining = $proc.StandardOutput.ReadLine())) {
                Write-Host $remaining
            }
            break
        }
    }

    $proc.WaitForExit()
    if ($proc.ExitCode -ne 0) {
        exit $proc.ExitCode
    }
} finally {
    if ($null -ne $proc) {
        try {
            if ($started -and -not $proc.HasExited) {
                # Allow a brief grace period for node to complete SIGINT shutdown on Ctrl+C.
                $exitedGracefully = $proc.WaitForExit(1500)
                if (-not $exitedGracefully -and -not $proc.HasExited) {
                    Stop-Process -Id $proc.Id -ErrorAction SilentlyContinue
                    $null = $proc.WaitForExit(3000)
                }
            }
        } catch {
            # Ignore cleanup errors if the child already exited.
        } finally {
            $proc.Dispose()
        }
    }
}
