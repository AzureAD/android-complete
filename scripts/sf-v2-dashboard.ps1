# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

param(
    [int]$Port = 4318,
    [switch]$NoOpen
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot
try {
    $argsList = @("tools\sf\cli.ts", "dashboard", "--port", "$Port")
    if (-not $NoOpen) { $argsList += "--open" }
    & node @argsList
} finally {
    Pop-Location
}
