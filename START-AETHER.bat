@echo off
setlocal
cd /d "%~dp0"

echo ==========================================
echo   AETHER Personal AI - start
echo ==========================================
echo.

if not exist "%~dp0.venv\Scripts\python.exe" (
    echo [FAIL] Not installed yet. Double-click INSTALL_AETHER.bat first.
    pause
    exit /b 1
)
if not exist "%~dp0.env" (
    echo [FAIL] .env not found. Double-click INSTALL_AETHER.bat first.
    pause
    exit /b 1
)

echo Starting the AETHER terminal assistant...
echo Press v for a voice call, space to pause, and q to quit.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-aether-terminal.ps1"
if errorlevel 1 (
    echo.
    echo [FAIL] AETHER failed to start. Check the messages above.
    pause
    exit /b 1
)
exit /b 0
