# Copyright (c) Microsoft Corporation. All rights reserved.

$script:SoftwareFactoryRoot = (Resolve-Path -LiteralPath $PSScriptRoot).Path

function sf-dashboard {
    [CmdletBinding()]
    param(
        [Nullable[int]]$Port = $null,
        [switch]$NoOpen,
        [switch]$Rebuild,
        [switch]$Stop
    )

    $launcher = Join-Path $script:SoftwareFactoryRoot 'sf-dashboard.ps1'
    if (-not (Test-Path -LiteralPath $launcher)) {
        throw "Software Factory launcher not found at '$launcher'."
    }

    $invokeParams = @{}
    if ($null -ne $Port) { $invokeParams['Port'] = $Port }
    if ($NoOpen) { $invokeParams['NoOpen'] = $true }
    if ($Rebuild) { $invokeParams['Rebuild'] = $true }
    if ($Stop) { $invokeParams['Stop'] = $true }
    & $launcher @invokeParams
}

function sf-doctor {
    [CmdletBinding()]
    param(
        [switch]$RequireRuntime
    )

    $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
    if ($null -eq $nodeCmd) {
        throw 'Software Factory requires Node.js 24+. Install Node.js 24+ and ensure "node" is on PATH.'
    }

    $cli = Join-Path $script:SoftwareFactoryRoot 'cli.ts'
    if (-not (Test-Path -LiteralPath $cli)) {
        throw "Software Factory CLI not found at '$cli'."
    }

    $cliArgs = @($cli, 'doctor')
    if ($RequireRuntime) { $cliArgs += '--require-runtime' }
    & $nodeCmd.Source @cliArgs
}
