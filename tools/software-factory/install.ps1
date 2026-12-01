# Copyright (c) Microsoft Corporation. All rights reserved.
[CmdletBinding()]
param(
    [switch]$WebUI,
    [switch]$CheckRuntime,
    [switch]$RegisterCommand,
    [string]$ProfilePath
)

$ErrorActionPreference = 'Stop'
$factoryRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$cli = Join-Path $factoryRoot 'cli.ts'
$web = Join-Path $factoryRoot 'web'
$profileScript = Join-Path $factoryRoot 'profile.ps1'
$version = & node --version
if ($LASTEXITCODE -ne 0 -or [int](($version -replace '^v', '') -split '\.')[0] -lt 24) {
    throw 'Software Factory requires Node.js 24+. Install it before running setup.'
}
$manifest = Get-Content -LiteralPath (Join-Path $factoryRoot 'package.json') -Raw | ConvertFrom-Json
if ($WebUI -and -not (Test-Path -LiteralPath (Join-Path $web 'package.json'))) {
    throw 'Optional Software Factory Web UI package (web/package.json) is not present in this checkout.'
}
if ($CheckRuntime -and (-not $manifest.scripts -or -not $manifest.scripts.PSObject.Properties['check:runtime'] -or -not (Test-Path -LiteralPath (Join-Path $factoryRoot 'runtime-check.ts')))) {
    throw 'The check:runtime script is not present in this checkout.'
}
if ($RegisterCommand -and -not (Test-Path -LiteralPath $profileScript)) {
    throw 'Software Factory PowerShell profile helper (profile.ps1) is not present in this checkout.'
}

# npm.ps1 re-evaluates its invocation; pass an ordinary variable, not $PSScriptRoot.
& npm --prefix $factoryRoot ci --include=optional --include=dev --no-audit --no-fund
if ($LASTEXITCODE -ne 0) { throw 'Software Factory core dependency installation failed.' }
if (Test-Path -LiteralPath $cli) {
    & node $cli doctor --require-runtime
} else {
    & node --input-type=module -e '
        import { pathToFileURL } from "node:url";
        const { FactoryError } = await import(pathToFileURL(process.argv[1]).href);
        const { requireRuntime } = await import(pathToFileURL(process.argv[2]).href);
        const { runtimeReport } = await import(pathToFileURL(process.argv[3]).href);
        try {
            requireRuntime();
            console.log(JSON.stringify(runtimeReport(), null, 2));
        } catch (error) {
            console.error(error instanceof FactoryError ? `${error.code}: ${error.message}` : error);
            process.exitCode = 1;
        }
    ' (Join-Path $factoryRoot 'core\contracts.ts') (Join-Path $factoryRoot 'core\runtime-health.ts') (Join-Path $factoryRoot 'core\doctor.ts')
}
if ($LASTEXITCODE -ne 0) { throw 'The Copilot SDK platform runtime is missing or incomplete. Setup is not complete; see the repair command above.' }
& npm --prefix $factoryRoot run check
if ($LASTEXITCODE -ne 0) { throw 'Software Factory type check failed.' }

if ($WebUI) {
    & npm --prefix $web ci --include=optional --include=dev --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw 'Optional UI dependency installation failed.' }
    & npm --prefix $web run build
    if ($LASTEXITCODE -ne 0) { throw 'Optional UI build failed.' }
}

if ($CheckRuntime) {
    & npm --prefix $factoryRoot run check:runtime
    if ($LASTEXITCODE -ne 0) { throw 'Native workflow registration/recovery check failed. No paid agents were launched.' }
}

if ($RegisterCommand) {
    $targetProfile = if ([string]::IsNullOrWhiteSpace($ProfilePath)) { $PROFILE } else { $ProfilePath }
    if ([string]::IsNullOrWhiteSpace($targetProfile)) {
        throw 'Unable to resolve PowerShell profile path. Pass -ProfilePath explicitly.'
    }

    $profileDir = Split-Path -Parent $targetProfile
    if (-not [string]::IsNullOrWhiteSpace($profileDir) -and -not (Test-Path -LiteralPath $profileDir)) {
        $null = New-Item -ItemType Directory -Path $profileDir -Force
    }

    $resolvedProfileScript = (Resolve-Path -LiteralPath $profileScript).Path
    $escapedProfileScript = $resolvedProfileScript -replace "'", "''"
    $startMarker = '# >>> software-factory >>>'
    $endMarker = '# <<< software-factory <<<'
    $existing = if (Test-Path -LiteralPath $targetProfile) { [System.IO.File]::ReadAllText($targetProfile) } else { '' }
    $nl = if ($existing -match '\r\n') { "`r`n" } elseif ($existing -match '\n') { "`n" } else { [Environment]::NewLine }
    $block = @(
        $startMarker
        "if (Test-Path -LiteralPath '$escapedProfileScript') { . '$escapedProfileScript' }"
        $endMarker
    ) -join $nl

    $hasStart = $existing -match '(?m)^# >>> software-factory >>>\r?$'
    $hasEnd = $existing -match '(?m)^# <<< software-factory <<<\r?$'
    $blockRegex = New-Object System.Text.RegularExpressions.Regex('(?ms)^# >>> software-factory >>>\r?\n.*?^# <<< software-factory <<<')
    if (($hasStart -or $hasEnd) -and -not $blockRegex.IsMatch($existing)) {
        throw "Existing PowerShell profile '$targetProfile' contains an incomplete or malformed software-factory marker block. Fix or remove it before re-running -RegisterCommand."
    }

    if ($blockRegex.IsMatch($existing)) {
        $updated = $blockRegex.Replace(
            $existing,
            [System.Text.RegularExpressions.MatchEvaluator]{ param($m) $block },
            1
        )
    } elseif ($existing.Length -eq 0) {
        $updated = $block + $nl
    } else {
        $separator = if ($existing.EndsWith("`r`n") -or $existing.EndsWith("`n")) {
            if ($existing.Trim().Length -gt 0) { $nl } else { '' }
        } else {
            $nl + $nl
        }
        $updated = $existing + $separator + $block + $nl
    }

    [System.IO.File]::WriteAllText($targetProfile, $updated, (New-Object System.Text.UTF8Encoding($false)))
    Write-Host "Registered 'sf-dashboard' and 'sf-doctor' in: $targetProfile"
    Write-Host 'Open a new PowerShell window or run: . $PROFILE'
}

Write-Host 'Software Factory core is installed. Start a new trusted Copilot app/CLI session in this repository.'
if ($WebUI -and (Test-Path -LiteralPath $cli)) {
    if ($RegisterCommand) {
        Write-Host 'Optional UI: sf-dashboard (or .\tools\software-factory\sf-dashboard.ps1)'
    } else {
        Write-Host "Optional UI: .\tools\software-factory\sf-dashboard.ps1 (or node `"$cli`" serve)"
    }
}
Write-Host 'No paid workflow, work item creation, or coding-agent dispatch was started.'
