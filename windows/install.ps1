# SPDX-License-Identifier: GPL-2.0-or-later
# One-command installer for Victus VoltGuard on Windows 11 (HP Victus 15 / HP BIOS 0x2B).
[CmdletBinding()]
param(
    [switch]$NoLaunch
)

$ErrorActionPreference = 'Stop'
$RepoUrl = if ($env:VCG_REPO_URL) { $env:VCG_REPO_URL } else { 'https://github.com/aucxtix/victus-voltguard' }
$Branch = if ($env:VCG_BRANCH) { $env:VCG_BRANCH } else { 'main' }
$InstallDir = Join-Path $env:ProgramFiles 'VictusVoltGuard'
$DataDir = Join-Path $env:ProgramData 'VictusVoltGuard'
$TaskName = 'VictusVoltGuard'

# 1. Self-elevate via UAC if not Administrator
$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host '==> Requesting Administrator privileges (UAC)...'
    $scriptPath = $MyInvocation.MyCommand.Path
    if (-not $scriptPath) {
        # Invoked via `irm ... | iex`: save bootstrap script to temp file and elevate
        $tmpScript = Join-Path $env:TEMP 'victus-voltguard-install.ps1'
        Invoke-WebRequest -UseBasicParsing -Uri "$RepoUrl/raw/$Branch/windows/install.ps1" -OutFile $tmpScript
        $scriptPath = $tmpScript
    }
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$scriptPath`"")
    if ($NoLaunch) { $argList += '-NoLaunch' }
    $proc = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $argList -Wait -PassThru
    exit $proc.ExitCode
}

# 2. Locate source root (either local repo or download zip archive)
$ScriptDir = if ($MyInvocation.MyCommand.Path) { Split-Path -Parent $MyInvocation.MyCommand.Path } else { $null }
$SourceRoot = if ($ScriptDir) { Split-Path -Parent $ScriptDir } else { $null }
$TempExtract = $null

if (-not $SourceRoot -or -not (Test-Path (Join-Path $SourceRoot 'backend\victus_charge_ctl.py'))) {
    Write-Host "==> Downloading Victus VoltGuard ($Branch)..."
    $TempExtract = Join-Path $env:TEMP ("vcg-src-" + [guid]::NewGuid().ToString('N'))
    $zipPath = "$TempExtract.zip"
    New-Item -ItemType Directory -Path $TempExtract -Force | Out-Null
    Invoke-WebRequest -UseBasicParsing -Uri "$RepoUrl/archive/refs/heads/$Branch.zip" -OutFile $zipPath
    Expand-Archive -Path $zipPath -DestinationPath $TempExtract -Force
    Remove-Item -Path $zipPath -Force -ErrorAction SilentlyContinue
    $SourceRoot = (Get-ChildItem -Path $TempExtract -Directory | Select-Object -First 1).FullName
}

function Find-Python3 {
    $candidates = @()
    foreach ($name in @('python', 'python3')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -notlike '*\WindowsApps\*') {
            $candidates += $cmd.Source
        }
    }
    $pyLauncher = Get-Command 'py' -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        try {
            $exe = & $pyLauncher.Source -3 -c "import sys; print(sys.executable)" 2>$null
            if ($exe -and (Test-Path $exe.Trim())) { $candidates += $exe.Trim() }
        } catch {}
    }
    foreach ($glob in @(
        (Join-Path $env:ProgramFiles 'Python3*\python.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*\python.exe')
    )) {
        Get-Item $glob -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object {
            $candidates += $_.FullName
        }
    }
    foreach ($pyPath in ($candidates | Select-Object -Unique)) {
        try {
            $ver = & $pyPath -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
            if ($ver -match '^3\.(1[0-9]|[2-9][0-9])') {
                return $pyPath
            }
        } catch {}
    }
    return $null
}

# 3. Ensure Python 3.10+ (with tkinter) is installed
$PythonExe = Find-Python3
if (-not $PythonExe) {
    Write-Host '==> Python 3.10+ not found. Installing Python 3.12 via winget...'
    if (-not (Get-Command 'winget' -ErrorAction SilentlyContinue)) {
        throw 'Python 3.10+ and winget were both missing. Install Python 3.12 from https://www.python.org/downloads/windows/ and re-run.'
    }
    & winget install -e --id Python.Python.3.12 --scope machine --accept-package-agreements --accept-source-agreements
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
    $PythonExe = Find-Python3
    if (-not $PythonExe) {
        throw 'Python installation completed, but python.exe is not in PATH yet. Open a new Administrator PowerShell and re-run.'
    }
}

$PythonwExe = Join-Path (Split-Path -Parent $PythonExe) 'pythonw.exe'
if (-not (Test-Path $PythonwExe)) { $PythonwExe = $PythonExe }
Write-Host "==> Using Python: $PythonExe"

# 4. Copy application files to Program Files & initialize ProgramData
Write-Host "==> Installing files to $InstallDir..."
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
New-Item -ItemType Directory -Path $DataDir -Force | Out-Null

foreach ($folder in @('app', 'backend', 'windows')) {
    $dst = Join-Path $InstallDir $folder
    if (Test-Path $dst) { Remove-Item -Path $dst -Recurse -Force }
    Copy-Item -Path (Join-Path $SourceRoot $folder) -Destination $dst -Recurse -Force
}
foreach ($file in @('README.md', 'LICENSE', 'pyproject.toml')) {
    $srcFile = Join-Path $SourceRoot $file
    if (Test-Path $srcFile) { Copy-Item -Path $srcFile -Destination (Join-Path $InstallDir $file) -Force }
}

# 5. Compile native .NET WMI Bridge (zero external SDK required on Windows 11)
$CscCandidates = @(
    (Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'),
    (Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe')
)
$CscExe = $CscCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($CscExe) {
    Write-Host '==> Compiling VictusWmiBridge.exe using .NET Framework csc.exe...'
    $csPath = Join-Path $InstallDir 'windows\VictusWmiBridge.cs'
    $exeOut = Join-Path $InstallDir 'VictusWmiBridge.exe'
    & $CscExe /nologo /optimize+ /platform:anycpu /target:exe /r:System.Management.dll /out:"$exeOut" "$csPath"
    if ($LASTEXITCODE -ne 0) {
        Write-Warning 'csc.exe compilation returned non-zero; falling back to built-in PowerShell WMI bridge.'
    }
} else {
    Write-Warning '.NET csc.exe not found; using built-in PowerShell WMI bridge.'
}

# 6. Create CLI launcher wrapper and ensure Machine PATH includes InstallDir
$CtlScript = Join-Path $InstallDir 'backend\victus_charge_ctl.py'
$GuiScript = Join-Path $InstallDir 'app\victus_charge_guard_gui.py'
$CtlCmd = "@echo off`r`n`"$PythonExe`" `"$CtlScript`" %*`r`n"
Set-Content -Path (Join-Path $InstallDir 'victus-charge-ctl.cmd') -Value $CtlCmd -Encoding Ascii

$MachinePath = [Environment]::GetEnvironmentVariable('Path', 'Machine')
if ($MachinePath -and ($MachinePath -split ';' | Where-Object { $_ -ieq $InstallDir }).Count -eq 0) {
    [Environment]::SetEnvironmentVariable('Path', "$MachinePath;$InstallDir", 'Machine')
}

# 7. Register SYSTEM Scheduled Task (Boot + 1-min + AC power change Event 105 + Wake Event 1)
Write-Host "==> Registering Windows Scheduled Task '$TaskName'..."
$TaskXmlPath = Join-Path $env:TEMP 'victus-voltguard-task.xml'
& $PythonExe -c "import sys, pathlib; sys.path.insert(0, r'$InstallDir\backend'); import victus_wmi_win as w; pathlib.Path(r'$TaskXmlPath').write_text(w.build_task_xml(r'$PythonwExe', r'$CtlScript'), encoding='utf-8')"
& schtasks /Create /TN $TaskName /XML "$TaskXmlPath" /F | Out-Null
Remove-Item -Path $TaskXmlPath -Force -ErrorAction SilentlyContinue

# Preserve existing config on upgrade; otherwise initialize disabled until user flips ON
$ConfPath = Join-Path $DataDir 'victus-charge-guard.conf'
if (-not (Test-Path $ConfPath)) {
    & $PythonExe -c "import sys; sys.path.insert(0, r'$InstallDir\backend'); import victus_charge_ctl as c; c.write_config(False, 75, 80)"
}
$IsEnabled = & $PythonExe -c "import sys; sys.path.insert(0, r'$InstallDir\backend'); import victus_charge_ctl as c; print(c.read_config()['ENABLED'])"
if ($IsEnabled.Trim() -ne '1') {
    & schtasks /Change /TN $TaskName /DISABLE 2>$null | Out-Null
}

# 8. Create Desktop & Start Menu shortcuts (with Run-As-Admin flag so toggling is instant)
function New-AdminShortcut {
    param([string]$ShortcutPath, [string]$TargetPath, [string]$Arguments, [string]$WorkingDir)
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($ShortcutPath)
    $sc.TargetPath = $TargetPath
    $sc.Arguments = $Arguments
    $sc.WorkingDirectory = $WorkingDir
    $sc.IconLocation = 'shell32.dll,238'
    $sc.Description = 'Victus VoltGuard - 80% Battery Charge Limiter & Direct AC Mode'
    $sc.Save()
    $bytes = [System.IO.File]::ReadAllBytes($ShortcutPath)
    $bytes[0x15] = $bytes[0x15] -bor 0x20
    [System.IO.File]::WriteAllBytes($ShortcutPath, $bytes)
}

$StartMenuDir = Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs'
$PublicDesktop = [Environment]::GetFolderPath('CommonDesktopDirectory')
New-AdminShortcut -ShortcutPath (Join-Path $StartMenuDir 'Victus VoltGuard.lnk') -TargetPath $PythonwExe -Arguments "`"$GuiScript`"" -WorkingDir $InstallDir
if ($PublicDesktop -and (Test-Path $PublicDesktop)) {
    New-AdminShortcut -ShortcutPath (Join-Path $PublicDesktop 'Victus VoltGuard.lnk') -TargetPath $PythonwExe -Arguments "`"$GuiScript`"" -WorkingDir $InstallDir
}

# 9. Verify status and clean temp folder
Write-Host '==> Verifying HP WMI & battery telemetry...'
& $PythonExe "$CtlScript" status --json

if ($TempExtract -and (Test-Path $TempExtract)) {
    Remove-Item -Path $TempExtract -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host '==> Installation complete!'
if (-not $NoLaunch) {
    Write-Host '==> Launching Victus VoltGuard...'
    Start-Process -FilePath $PythonwExe -ArgumentList "`"$GuiScript`"" -WorkingDirectory $InstallDir
}
