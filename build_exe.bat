@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
set "VERSION=%~1"
if "%VERSION%"=="" set "VERSION=1.0.0.5"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build_windows.ps1" -Version "%VERSION%"
if errorlevel 1 goto failed
exit /b 0
:failed
echo Build failed. Review the error above.
pause
exit /b 1
