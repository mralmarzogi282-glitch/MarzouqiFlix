@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
powershell.exe -NoProfile -ExecutionPolicy Bypass -File ".\build_windows.ps1" -Version 1.0.0.7
exit /b %ERRORLEVEL%
