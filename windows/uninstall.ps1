# SPDX-License-Identifier: GPL-2.0-or-later
# Cleanly disable charge limit (restore auto charging) and remove Victus VoltGuard on Windows 11.
$ErrorActionPreference = 'Continue'
$InstallDir = Join-Path $env:ProgramFiles 'VictusVoltGuard'
$DataDir = Join-Path $env:ProgramData 'VictusVoltGuard'
$TaskName = 'VictusVoltGuard'

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    $scriptPath = $MyInvocation.MyCommand.Path
    $proc = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$scriptPath`"") -Wait -PassThru
    exit $proc.ExitCode
}

Write-Host '==> Restoring normal battery charging (auto)...'
$CtlScript = Join-Path $InstallDir 'backend\victus_charge_ctl.py'
$PyCmd = Get-Command python -ErrorAction SilentlyContinue
if ($PyCmd -and (Test-Path $CtlScript)) {
    & $PyCmd.Source "$CtlScript" disable | Out-Null
} elseif (Test-Path (Join-Path $InstallDir 'VictusWmiBridge.exe')) {
    & (Join-Path $InstallDir 'VictusWmiBridge.exe') set-mode auto | Out-Null
}

Write-Host "==> Removing Scheduled Task '$TaskName'..."
& schtasks /Delete /TN $TaskName /F 2>$null | Out-Null

Write-Host '==> Removing shortcuts and program files...'
$StartMenuLnk = Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs\Victus VoltGuard.lnk'
$DesktopLnk = Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'Victus VoltGuard.lnk'
foreach ($lnk in @($StartMenuLnk, $DesktopLnk)) {
    if (Test-Path $lnk) { Remove-Item -Path $lnk -Force -ErrorAction SilentlyContinue }
}

if (Test-Path $InstallDir) { Remove-Item -Path $InstallDir -Recurse -Force -ErrorAction SilentlyContinue }
if (Test-Path $DataDir) { Remove-Item -Path $DataDir -Recurse -Force -ErrorAction SilentlyContinue }

Write-Host 'SUCCESS: Victus VoltGuard has been completely uninstalled.'
