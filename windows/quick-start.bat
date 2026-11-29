@echo off
REM One-click Windows 11 launcher & installer for Victus VoltGuard
setlocal
set "SCRIPT_DIR=%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%install.ps1"
if errorlevel 1 (
    echo.
    echo Installation encountered an error. Review the message above.
    pause
    exit /b 1
)
