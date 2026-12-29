# Copyright (c) Microsoft Corporation. All rights reserved.
# AC-only Modern Standby (S0) keep-awake helper for the Release Console scheduler.
# Holds ES_CONTINUOUS | ES_SYSTEM_REQUIRED only while plugged into AC power and while
# the parent Node server PID is alive. Display still turns off and locks normally.
[CmdletBinding()]
param(
    [int]$ParentPid = 0,
    [int]$CheckIntervalSeconds = 30
)

$ErrorActionPreference = 'Stop'

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class ReleaseConsolePower {
    public const uint ES_CONTINUOUS       = 0x80000000;
    public const uint ES_SYSTEM_REQUIRED  = 0x00000001;

    [StructLayout(LayoutKind.Sequential)]
    public struct SYSTEM_POWER_STATUS {
        public byte ACLineStatus;        // 0 = Offline (battery), 1 = Online (AC), 255 = Unknown
        public byte BatteryFlag;
        public byte BatteryLifePercent;
        public byte SystemStatusFlag;
        public uint BatteryLifeTime;
        public uint BatteryFullLifeTime;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern uint SetThreadExecutionState(uint esFlags);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool GetSystemPowerStatus(out SYSTEM_POWER_STATUS lpSystemPowerStatus);

    public static bool IsOnAcPower() {
        SYSTEM_POWER_STATUS st;
        if (!GetSystemPowerStatus(out st)) return false;
        return st.ACLineStatus == 1;
    }
}
'@

$holding = $false
try {
    while ($true) {
        if ($ParentPid -gt 0) {
            $parent = Get-Process -Id $ParentPid -ErrorAction SilentlyContinue
            if (-not $parent) {
                break
            }
        }
        $onAc = [ReleaseConsolePower]::IsOnAcPower()
        if ($onAc) {
            [void][ReleaseConsolePower]::SetThreadExecutionState(
                [ReleaseConsolePower]::ES_CONTINUOUS -bor [ReleaseConsolePower]::ES_SYSTEM_REQUIRED
            )
            $holding = $true
        } elseif ($holding) {
            [void][ReleaseConsolePower]::SetThreadExecutionState([ReleaseConsolePower]::ES_CONTINUOUS)
            $holding = $false
        }
        Start-Sleep -Seconds ([Math]::Max(5, $CheckIntervalSeconds))
    }
} finally {
    [void][ReleaseConsolePower]::SetThreadExecutionState([ReleaseConsolePower]::ES_CONTINUOUS)
}
