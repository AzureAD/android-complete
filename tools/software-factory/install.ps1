# Copyright (c) Microsoft Corporation. All rights reserved.
[CmdletBinding()]
param(
    [switch]$WebUI,
    [switch]$NoWebUI,
    [switch]$CheckRuntime,
    [switch]$RegisterCommand,
    [switch]$NoProfile,
    [switch]$NoNodeInstall,
    [string]$ProfilePath
)

$ErrorActionPreference = 'Stop'

if ($WebUI -and $NoWebUI) {
    throw 'Cannot pass both -WebUI and -NoWebUI.'
}
if ($RegisterCommand -and $NoProfile) {
    throw 'Cannot pass both -RegisterCommand and -NoProfile.'
}

function Get-NodeVersionInfo {
    $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
    if ($null -eq $nodeCmd) {
        return [pscustomobject]@{
            Found     = $false
            Supported = $false
            Version   = $null
            Source    = $null
        }
    }
    $verLines = @(& $nodeCmd.Source --version 2>$null)
    $ver = if ($verLines.Count -gt 0) { ([string]$verLines[0]).Trim() } else { $null }
    $major = 0
    $supported = ($LASTEXITCODE -eq 0) -and (-not [string]::IsNullOrWhiteSpace($ver)) -and ($ver -match '^v(\d+)\.') -and [int]::TryParse($Matches[1], [ref]$major) -and ($major -ge 24)
    return [pscustomobject]@{
        Found     = $true
        Supported = $supported
        Version   = if ($null -ne $ver) { $ver } else { '' }
        Source    = $nodeCmd.Source
    }
}

function Update-ProcessPathFromRegistry {
    $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    $entries = New-Object System.Collections.Generic.List[string]
    $sources = @(
        $env:PATH
        [System.Environment]::GetEnvironmentVariable('Path', 'User')
        [System.Environment]::GetEnvironmentVariable('Path', 'Machine')
    )
    foreach ($source in $sources) {
        if ([string]::IsNullOrWhiteSpace($source)) { continue }
        foreach ($part in ($source -split ';')) {
            $trimmed = $part.Trim()
            if ([string]::IsNullOrWhiteSpace($trimmed)) { continue }
            if ($seen.Add($trimmed)) {
                $entries.Add($trimmed)
            }
        }
    }
    $defaultNodeDir = 'C:\Program Files\nodejs'
    if ((Test-Path -LiteralPath $defaultNodeDir) -and $seen.Add($defaultNodeDir)) {
        $entries.Add($defaultNodeDir)
    }
    $env:PATH = $entries -join ';'
}

function Get-WindowsAnsiEncoding {
    if ($PSVersionTable.PSEdition -eq 'Desktop') {
        return [System.Text.Encoding]::Default
    }
    if ([System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT) {
        try {
            [System.Text.Encoding]::RegisterProvider([System.Text.CodePagesEncodingProvider]::Instance)
            return [System.Text.Encoding]::GetEncoding(0)
        } catch {
            # Fall back to UTF-8 if the Windows code page provider is unavailable.
        }
    }
    return (New-Object System.Text.UTF8Encoding($false))
}

function Read-ProfileFile {
    param([string]$Path)
    $utf8Bom = New-Object System.Text.UTF8Encoding($true)
    if (-not (Test-Path -LiteralPath $Path)) {
        return [pscustomobject]@{
            Content  = ''
            Encoding = $utf8Bom
        }
    }

    [byte[]]$bytes = [System.IO.File]::ReadAllBytes($Path)
    $detectedEncoding = $null
    $bomLength = 0

    if ($bytes.Length -ge 4 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE -and $bytes[2] -eq 0x00 -and $bytes[3] -eq 0x00) {
        $detectedEncoding = New-Object System.Text.UTF32Encoding($false, $true)
        $bomLength = 4
    } elseif ($bytes.Length -ge 4 -and $bytes[0] -eq 0x00 -and $bytes[1] -eq 0x00 -and $bytes[2] -eq 0xFE -and $bytes[3] -eq 0xFF) {
        $detectedEncoding = New-Object System.Text.UTF32Encoding($true, $true)
        $bomLength = 4
    } elseif ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
        $detectedEncoding = $utf8Bom
        $bomLength = 3
    } elseif ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFF -and $bytes[1] -eq 0xFE) {
        $detectedEncoding = New-Object System.Text.UnicodeEncoding($false, $true)
        $bomLength = 2
    } elseif ($bytes.Length -ge 2 -and $bytes[0] -eq 0xFE -and $bytes[1] -eq 0xFF) {
        $detectedEncoding = New-Object System.Text.UnicodeEncoding($true, $true)
        $bomLength = 2
    }

    if ($null -ne $detectedEncoding) {
        $content = $detectedEncoding.GetString($bytes, $bomLength, $bytes.Length - $bomLength)
        return [pscustomobject]@{
            Content  = $content
            Encoding = $detectedEncoding
        }
    }

    $strictUtf8 = New-Object System.Text.UTF8Encoding($false, $true)
    try {
        $content = $strictUtf8.GetString($bytes)
    } catch [System.Text.DecoderFallbackException] {
        $ansiEncoding = Get-WindowsAnsiEncoding
        $content = $ansiEncoding.GetString($bytes)
    }

    return [pscustomobject]@{
        Content  = $content
        Encoding = $utf8Bom
    }
}

$isWindowsHost = [System.Environment]::OSVersion.Platform -eq [System.PlatformID]::Win32NT
$factoryRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path
$cli = Join-Path $factoryRoot 'cli.ts'
$web = Join-Path $factoryRoot 'web'
$webPackageJson = Join-Path $web 'package.json'
$profileScript = Join-Path $factoryRoot 'profile.ps1'

$nodeInfo = Get-NodeVersionInfo
if (-not $nodeInfo.Supported) {
    $foundSummary = if ($nodeInfo.Found) {
        "Found Node.js $($nodeInfo.Version) at '$($nodeInfo.Source)'."
    } else {
        'Node.js was not found on PATH.'
    }
    $wingetCmd = if ($isWindowsHost -and -not $NoNodeInstall) {
        Get-Command winget -ErrorAction SilentlyContinue
    } else {
        $null
    }

    if ($null -ne $wingetCmd) {
        Write-Host "Software Factory requires Node.js 24+. $foundSummary Installing OpenJS.NodeJS.LTS via winget..."
        & $wingetCmd.Source install --id OpenJS.NodeJS.LTS --exact --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) {
            throw "Software Factory requires Node.js 24+. Automatic installation via winget failed (exit code $LASTEXITCODE). Install Node.js 24+ manually with: winget install --id OpenJS.NodeJS.LTS --exact (or download from https://nodejs.org/), then open a new PowerShell window and re-run .\tools\software-factory\install.ps1."
        }
        Update-ProcessPathFromRegistry
        $nodeInfo = Get-NodeVersionInfo
        if (-not $nodeInfo.Supported) {
            $afterSummary = if ($nodeInfo.Found) {
                "PATH still resolves older Node.js $($nodeInfo.Version) at '$($nodeInfo.Source)' (for example from nvm or another version manager)."
            } else {
                'Node.js is still not visible on PATH in this shell.'
            }
            throw "Software Factory requires Node.js 24+. winget completed, but $afterSummary Open a new PowerShell window (or switch to Node 24+ in your version manager) and re-run .\tools\software-factory\install.ps1. Manual install: winget install --id OpenJS.NodeJS.LTS --exact (or https://nodejs.org/)."
        }
    } else {
        throw "Software Factory requires Node.js 24+. $foundSummary Install Node.js 24+ with: winget install --id OpenJS.NodeJS.LTS --exact (or download from https://nodejs.org/), then open a new PowerShell window and re-run .\tools\software-factory\install.ps1."
    }
}

$manifest = Get-Content -LiteralPath (Join-Path $factoryRoot 'package.json') -Raw | ConvertFrom-Json
$hasWebUI = Test-Path -LiteralPath $webPackageJson
$hasProfileScript = Test-Path -LiteralPath $profileScript
if ($WebUI -and -not $hasWebUI) {
    throw 'Optional Software Factory Web UI package (web/package.json) is not present in this checkout.'
}
if ($CheckRuntime -and (-not $manifest.scripts -or -not $manifest.scripts.PSObject.Properties['check:runtime'] -or -not (Test-Path -LiteralPath (Join-Path $factoryRoot 'runtime-check.ts')))) {
    throw 'The check:runtime script is not present in this checkout.'
}
if ($RegisterCommand -and -not $hasProfileScript) {
    throw 'Software Factory PowerShell profile helper (profile.ps1) is not present in this checkout.'
}

$shouldBuildWebUI = (-not $NoWebUI) -and ($WebUI -or $hasWebUI)
$isCi = ($env:CI -eq 'true') -or ($env:TF_BUILD -eq 'True')
$hasExplicitProfilePath = -not [string]::IsNullOrWhiteSpace($ProfilePath)
$shouldRegisterCommand = (-not $NoProfile) -and $hasProfileScript -and ($RegisterCommand -or $hasExplicitProfilePath -or (-not $isCi))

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

if ($shouldBuildWebUI) {
    & npm --prefix $web ci --include=optional --include=dev --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw 'Optional UI dependency installation failed.' }
    & npm --prefix $web run build
    if ($LASTEXITCODE -ne 0) { throw 'Optional UI build failed.' }
}

if ($CheckRuntime) {
    & npm --prefix $factoryRoot run check:runtime
    if ($LASTEXITCODE -ne 0) { throw 'Native workflow registration/recovery check failed. No paid agents were launched.' }
}

if ($shouldRegisterCommand) {
    $targetProfile = if ($hasExplicitProfilePath) { $ProfilePath } else { $PROFILE }
    if ([string]::IsNullOrWhiteSpace($targetProfile)) {
        throw 'Unable to resolve PowerShell profile path. Pass -ProfilePath explicitly.'
    }
    $resolvedTargetProfile = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($targetProfile)

    $profileDir = Split-Path -Parent $resolvedTargetProfile
    if (-not [string]::IsNullOrWhiteSpace($profileDir) -and -not (Test-Path -LiteralPath $profileDir)) {
        $null = New-Item -ItemType Directory -Path $profileDir -Force
    }

    $resolvedProfileScript = (Resolve-Path -LiteralPath $profileScript).Path
    $escapedProfileScript = $resolvedProfileScript -replace "'", "''"
    $startMarker = '# >>> software-factory >>>'
    $endMarker = '# <<< software-factory <<<'
    $profileData = Read-ProfileFile -Path $resolvedTargetProfile
    $existing = $profileData.Content
    $profileEncoding = $profileData.Encoding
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
        throw "Existing PowerShell profile '$targetProfile' contains an incomplete or malformed software-factory marker block. Fix or remove it before re-running setup."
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

    [System.IO.File]::WriteAllText($resolvedTargetProfile, $updated, $profileEncoding)
    Write-Host "Registered 'sf-dashboard' and 'sf-doctor' in: $resolvedTargetProfile"
    Write-Host 'Open a new PowerShell window or run: . $PROFILE'
}

Write-Host 'Software Factory core is installed. Start a new trusted Copilot app/CLI session in this repository.'
if ($shouldBuildWebUI -and (Test-Path -LiteralPath $cli)) {
    if ($shouldRegisterCommand) {
        Write-Host 'Dashboard ready: open a new PowerShell window (or run `. $PROFILE`), then run: sf-dashboard'
        Write-Host 'Or launch directly without reloading your profile: .\tools\software-factory\sf-dashboard.ps1'
    } else {
        Write-Host "Dashboard ready: .\tools\software-factory\sf-dashboard.ps1 (or node `"$cli`" serve)"
    }
}
Write-Host 'No paid workflow, work item creation, or coding-agent dispatch was started.'
