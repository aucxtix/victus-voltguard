#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Windows 11 WMI, Scheduled Task, and Admin elevation backend for Victus VoltGuard."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

TASK_NAME = "VictusVoltGuard"
WIN_PROGRAM_FILES = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "VictusVoltGuard"
WIN_PROGRAM_DATA = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "VictusVoltGuard"
BRIDGE_EXE_CANDIDATES = (
    WIN_PROGRAM_FILES / "VictusWmiBridge.exe",
    Path(__file__).resolve().parent.parent / "windows" / "VictusWmiBridge.exe",
)

# Built-in PowerShell fallback when VictusWmiBridge.exe has not been compiled yet.
POWERSHELL_STATUS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class WinPower {
    [StructLayout(LayoutKind.Sequential)]
    public struct SYSTEM_POWER_STATUS {
        public byte ACLineStatus;
        public byte BatteryFlag;
        public byte BatteryLifePercent;
        public byte SystemStatusFlag;
        public uint BatteryLifeTime;
        public uint BatteryFullLifeTime;
    }
    [DllImport("kernel32.dll")]
    public static extern bool GetSystemPowerStatus(out SYSTEM_POWER_STATUS s);
}
"@
$sps = New-Object WinPower+SYSTEM_POWER_STATUS
$hasSps = [WinPower]::GetSystemPowerStatus([ref]$sps)
$bb = Get-CimInstance -ClassName Win32_BaseBoard -ErrorAction SilentlyContinue | Select-Object -First 1
$cs = Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction SilentlyContinue | Select-Object -First 1
$bios = Get-CimInstance -ClassName Win32_BIOS -ErrorAction SilentlyContinue | Select-Object -First 1
$bs = Get-CimInstance -Namespace root\wmi -ClassName BatteryStatus -ErrorAction SilentlyContinue | Select-Object -First 1
$bf = Get-CimInstance -Namespace root\wmi -ClassName BatteryFullChargedCapacity -ErrorAction SilentlyContinue | Select-Object -First 1
$bsd = Get-CimInstance -Namespace root\wmi -ClassName BatteryStaticData -ErrorAction SilentlyContinue | Select-Object -First 1
$bc = Get-CimInstance -Namespace root\wmi -ClassName BatteryCycleCount -ErrorAction SilentlyContinue | Select-Object -First 1

$cap = if ($hasSps -and $sps.BatteryLifePercent -le 100) { [int]$sps.BatteryLifePercent } else { $null }
$ac = if ($hasSps -and $sps.ACLineStatus -eq 1) { $true } elseif ($hasSps -and $sps.ACLineStatus -eq 0) { $false } else { $null }
$batStatus = 'Unknown'
$voltV = $null
$pwrW = $null
if ($bs) {
    if ($bs.Charging) { $batStatus = 'Charging' }
    elseif ($bs.Discharging) { $batStatus = 'Discharging' }
    elseif ($bs.PowerOnline) { $batStatus = 'Not charging' }
    if ($bs.Voltage -gt 0) { $voltV = [math]::Round($bs.Voltage / 1000.0, 2) }
    $rate = 0
    if ($null -ne $bs.ChargeRate -and $bs.ChargeRate -ne -2147483648) { $rate = [math]::Max($rate, [math]::Abs($bs.ChargeRate)) }
    if ($null -ne $bs.DischargeRate -and $bs.DischargeRate -ne -2147483648) { $rate = [math]::Max($rate, [math]::Abs($bs.DischargeRate)) }
    $pwrW = [math]::Round($rate / 1000.0, 2)
}
$health = $null
if ($bf -and $bsd -and $bsd.DesignedCapacity -gt 0 -and $bf.FullChargedCapacity -gt 0) {
    $health = [math]::Round([math]::Min(100.0, ($bf.FullChargedCapacity / $bsd.DesignedCapacity) * 100.0), 1)
}
$cycles = if ($bc -and $bc.CycleCount -ge 0) { [int]$bc.CycleCount } else { $null }

$wmiReady = $false
$wmiErr = $null
$curMode = $null
try {
    $scope = New-Object System.Management.ManagementScope('\\.\root\wmi')
    $scope.Connect()
    $target = (New-Object System.Management.ManagementObjectSearcher($scope, 'SELECT * FROM hpqBIntM')).Get() | Select-Object -First 1
    if (-not $target) { throw 'hpqBIntM WMI interface not found' }
    $inCls = New-Object System.Management.ManagementClass($scope, (New-Object System.Management.ManagementPath('hpqBDataIn')), $null)
    $callRead = {
        param([byte[]]$buf)
        $req = $inCls.CreateInstance()
        $req['Sign'] = [byte[]](83,69,67,85)
        $req['Command'] = [uint32]1
        $req['CommandType'] = [uint32]0x2B
        $req['Size'] = [uint32]$buf.Length
        if ($buf.Length -gt 0) { $req['hpqBData'] = $buf }
        $inP = $target.GetMethodParameters('hpqBIOSInt4')
        $inP['InData'] = $req
        return $target.InvokeMethod('hpqBIOSInt4', $inP, $null)['OutData']
    }
    $out = & $callRead ([byte[]](0,0,0,0))
    if ([uint32]$out['rwReturnCode'] -eq 5) { $out = & $callRead ([byte[]]@()) }
    if ([uint32]$out['rwReturnCode'] -ne 0) { throw ("BIOS return code " + $out['rwReturnCode']) }
    $code = ([byte[]]$out['Data'])[0]
    $curMode = switch ($code) {
        0 { 'auto' }
        1 { 'auto' }
        2 { 'force-discharge' }
        4 { 'inhibit-charge' }
        5 { 'inhibit-charge' }
        6 { 'inhibit-charge' }
        default { "unknown($code)" }
    }
    $wmiReady = $true
} catch {
    $wmiErr = $_.Exception.Message
}

[PSCustomObject]@{
    board_vendor = if ($bb) { "$($bb.Manufacturer)".Trim() } else { 'Unknown' }
    board_name = if ($bb) { "$($bb.Product)".Trim() } else { 'Unknown' }
    product_name = if ($cs) { "$($cs.Model)".Trim() } else { 'Unknown' }
    bios_version = if ($bios) { "$($bios.SMBIOSBIOSVersion)".Trim() } else { 'Unknown' }
    wmi_ready = $wmiReady
    wmi_error = $wmiErr
    current_behaviour = $curMode
    capacity = $cap
    ac_online = $ac
    battery_status = $batStatus
    power_now_w = $pwrW
    battery_voltage_v = $voltV
    battery_health_pct = $health
    cycle_count = $cycles
} | ConvertTo-Json -Compress
"""

POWERSHELL_SET_SCRIPT = r"""
param([Parameter(Mandatory=$true)][ValidateSet('auto','inhibit-charge','force-discharge')][string]$Mode)
$ErrorActionPreference = 'Stop'
$modeByte = switch ($Mode) { 'auto' { 0 } 'force-discharge' { 2 } 'inhibit-charge' { 5 } }
$scope = New-Object System.Management.ManagementScope('\\.\root\wmi')
$scope.Connect()
$target = (New-Object System.Management.ManagementObjectSearcher($scope, 'SELECT * FROM hpqBIntM')).Get() | Select-Object -First 1
if (-not $target) { throw 'hpqBIntM WMI interface not found (run as Administrator on an HP laptop).' }
$inCls = New-Object System.Management.ManagementClass($scope, (New-Object System.Management.ManagementPath('hpqBDataIn')), $null)
$req = $inCls.CreateInstance()
$req['Sign'] = [byte[]](83,69,67,85)
$req['Command'] = [uint32]2
$req['CommandType'] = [uint32]0x2B
$req['Size'] = [uint32]4
$req['hpqBData'] = [byte[]](0, $modeByte, 0, 0)
$inP = $target.GetMethodParameters('hpqBIOSInt0')
$inP['InData'] = $req
$out = $target.InvokeMethod('hpqBIOSInt0', $inP, $null)['OutData']
if ([uint32]$out['rwReturnCode'] -ne 0) { throw ("BIOS return code " + $out['rwReturnCode']) }
Write-Output "OK:$Mode"
"""


def _no_window_kwargs() -> dict[str, Any]:
