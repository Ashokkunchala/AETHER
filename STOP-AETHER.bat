@echo off
setlocal
cd /d "%~dp0"

echo ==========================================
echo   AETHER Personal AI - stop
echo ==========================================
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
    set "answer=N"
    set /p answer=
    if /i "%answer%"=="y" set "extra=-RemoveAutoStart"
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop-aether.ps1" %extra%
if errorlevel 1 (
    echo.
    echo [FAIL] Stop script reported an error. See messages above.
    pause
    exit /b 1
)
echo.
pause
exit /b 0
