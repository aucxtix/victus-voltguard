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
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def is_admin() -> bool:
    """Return True when running with Windows Administrator privileges (or test override)."""
    if os.environ.get("VCG_SKIP_ROOT_CHECK") == "1":
        return True
    if sys.platform != "win32":
        return os.geteuid() == 0
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        return False


def find_bridge_exe() -> Path | None:
    """Return compiled VictusWmiBridge.exe if present."""
    override = os.environ.get("VCG_WIN_BRIDGE_EXE")
    if override:
        p = Path(override)
        return p if p.is_file() else None
    for candidate in BRIDGE_EXE_CANDIDATES:
        if candidate.is_file():
            return candidate
    return None


def _run_powershell(script: str, extra_args: list[str] | None = None) -> subprocess.CompletedProcess[str]:
    ps = shutil.which("powershell.exe") or shutil.which("powershell") or "powershell.exe"
    cmd = [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script]
    if extra_args:
        cmd.extend(extra_args)
    return subprocess.run(cmd, text=True, capture_output=True, **_no_window_kwargs())


def query_hardware_status() -> dict[str, Any]:
    """Query HP WMI (hpqBIntM) and Windows battery telemetry as a normalized dict."""
    override_json = os.environ.get("VCG_WIN_STATUS_FILE")
    if override_json:
        return json.loads(Path(override_json).read_text(encoding="utf-8"))

    bridge = find_bridge_exe()
    if bridge is not None:
        res = subprocess.run([str(bridge), "status"], text=True, capture_output=True, **_no_window_kwargs())
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout.strip())
        raise RuntimeError(res.stderr.strip() or f"VictusWmiBridge failed ({res.returncode})")

    res = _run_powershell(POWERSHELL_STATUS_SCRIPT)
    if res.returncode != 0 or not res.stdout.strip():
        raise RuntimeError(res.stderr.strip() or f"PowerShell WMI query failed ({res.returncode})")
    return json.loads(res.stdout.strip())


def set_charge_mode(mode: str) -> None:
    """Write HP WMI 0x2B mode ('auto', 'inhibit-charge', or 'force-discharge')."""
    if mode not in ("auto", "inhibit-charge", "force-discharge"):
        raise ValueError(f"Unsupported Windows charge mode: {mode}")

    override_mode_file = os.environ.get("VCG_WIN_MODE_FILE")
    if override_mode_file:
        Path(override_mode_file).write_text(f"{mode}\n", encoding="utf-8")
        return

    bridge = find_bridge_exe()
    if bridge is not None:
        res = subprocess.run(
            [str(bridge), "set-mode", mode],
            text=True,
            capture_output=True,
            **_no_window_kwargs(),
        )
        if res.returncode == 0:
            return
        raise RuntimeError(res.stderr.strip() or f"VictusWmiBridge set-mode failed ({res.returncode})")

    res = _run_powershell(POWERSHELL_SET_SCRIPT, extra_args=["-Mode", mode])
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"PowerShell set-mode failed ({res.returncode})")


def is_task_installed() -> bool:
    """Return True if the VictusVoltGuard Windows Scheduled Task is registered."""
    if os.environ.get("VCG_SKIP_SYSTEMCTL") == "1":
        return os.environ.get("VCG_WIN_TASK_INSTALLED", "1") == "1"
    if not shutil.which("schtasks"):
        return False
    res = subprocess.run(
        ["schtasks", "/Query", "/TN", TASK_NAME],
        text=True,
        capture_output=True,
        **_no_window_kwargs(),
    )
    return res.returncode == 0


def is_task_enabled() -> bool:
    """Return True if the VictusVoltGuard Scheduled Task is enabled/ready."""
    if os.environ.get("VCG_SKIP_SYSTEMCTL") == "1":
        return os.environ.get("VCG_WIN_TASK_ENABLED", "1") == "1"
    if not shutil.which("schtasks"):
        return False
    res = subprocess.run(
        ["schtasks", "/Query", "/TN", TASK_NAME, "/FO", "CSV", "/NH"],
        text=True,
        capture_output=True,
        **_no_window_kwargs(),
    )
    if res.returncode != 0:
        return False
    return "disabled" not in res.stdout.lower()


def set_task_enabled(enabled: bool) -> None:
    """Enable or disable the Windows Scheduled Task without failing if absent."""
    if os.environ.get("VCG_SKIP_SYSTEMCTL") == "1":
        return
    flag = "/ENABLE" if enabled else "/DISABLE"
    subprocess.run(
        ["schtasks", "/Change", "/TN", TASK_NAME, flag],
        check=False,
        text=True,
        capture_output=True,
        **_no_window_kwargs(),
    )


def build_task_xml(pythonw_path: str, ctl_script_path: str) -> str:
    """Build Windows 11 Task Scheduler XML with boot, 1-min timer, AC change & resume triggers."""
    def esc(val: str) -> str:
        return (
            val.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Victus VoltGuard 80% battery charge limit controller (HP WMI 0x2B)</Description>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger>
      <Enabled>true</Enabled>
    </BootTrigger>
    <TimeTrigger>
      <Repetition>
        <Interval>PT1M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="System"&gt;&lt;Select Path="System"&gt;*[System[Provider[@Name='Microsoft-Windows-Kernel-Power'] and EventID=105]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription>
    </EventTrigger>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="System"&gt;&lt;Select Path="System"&gt;*[System[Provider[@Name='Microsoft-Windows-Power-Troubleshooter'] and EventID=1]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription>
    </EventTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>S-1-5-18</UserId>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>true</Hidden>
    <ExecutionTimeLimit>PT1M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{esc(pythonw_path)}</Command>
      <Arguments>"{esc(ctl_script_path)}" apply</Arguments>
    </Exec>
  </Actions>
</Task>
"""


def run_elevated_ctl(args: list[str], ctl_script: Path, timeout_ms: int = 30000) -> int:
    """Trigger UAC elevation via ShellExecuteExW('runas') and wait for real exit code."""
    if sys.platform != "win32":
        raise RuntimeError("UAC elevation is only supported on Windows.")

    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIconOrMonitor", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SW_HIDE = 0
    py_exe = sys.executable
    if py_exe.lower().endswith("python.exe"):
        pyw = Path(py_exe).with_name("pythonw.exe")
        if pyw.is_file():
            py_exe = str(pyw)

    sei = SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    sei.fMask = SEE_MASK_NOCLOSEPROCESS
    sei.lpVerb = "runas"
    sei.lpFile = py_exe
    sei.lpParameters = subprocess.list2cmdline([str(ctl_script), *args])
    sei.lpDirectory = str(ctl_script.parent)
    sei.nShow = SW_HIDE

    shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    if not shell32.ShellExecuteExW(ctypes.byref(sei)):
        raise PermissionError("UAC elevation cancelled or failed.")

    if not sei.hProcess:
        return 0
    try:
        wait_res = kernel32.WaitForSingleObject(sei.hProcess, timeout_ms)
        if wait_res != 0:
            raise TimeoutError("Elevated command timed out.")
        exit_code = wintypes.DWORD(1)
        kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(exit_code))
        return int(exit_code.value)
    finally:
        kernel32.CloseHandle(sei.hProcess)
