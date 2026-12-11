@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

echo ==========================================
echo   AETHER Personal AI - stop
echo ==========================================
echo   Stops only AETHER's own processes.
echo.

where powershell >nul 2>nul
if errorlevel 1 (
    echo [FAIL] PowerShell not found.
    pause
    exit /b 1
)

set "extra="
if /i "%~1"=="/remove-autostart" set "extra=-RemoveAutoStart"
if not defined extra (
    echo Also stop AETHER from starting when you sign in to Windows? [y/N]
    set "answer="
    set /p "answer="
    if /i "!answer!"=="y" set "extra=-RemoveAutoStart"
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop-aether.ps1" %extra%
if errorlevel 1 (
    echo.
    echo [FAIL] AETHER may still be running. See the messages above.
    pause
    exit /b 1
)
echo.
pause
exit /b 0
