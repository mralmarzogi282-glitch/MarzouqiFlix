@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0start_background.vbs" (
    echo Missing start_background.vbs. Make sure all project files are in place.
    pause
    exit /b 1
)
wscript.exe "%~dp0start_background.vbs"
if errorlevel 1 (
    echo Could not send the background start request.
    pause
    exit /b 1
)
echo MarzouqiFlix start request sent in the background.
echo This PC: http://127.0.0.1:5000
echo For phone access, use the LAN URL printed in data\windows-startup.log; keep both devices on the same Wi-Fi.
timeout /t 2 >nul
exit /b 0
