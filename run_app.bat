@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title MarzouqiFlix Tray Manager
set "PYEXE="

if exist "%~dp0.venv\Scripts\python.exe" (
  set "PYEXE=%~dp0.venv\Scripts\python.exe"
  goto CHECKPY
)

where py >nul 2>nul
if not errorlevel 1 (
  for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do set "PYEXE=%%P"
  if defined PYEXE goto CHECKPY
)

where python >nul 2>nul
if not errorlevel 1 (
  for /f "delims=" %%P in ('python -c "import sys; print(sys.executable)" 2^>nul') do set "PYEXE=%%P"
  if defined PYEXE goto CHECKPY
)

echo Python 3 was not found. Install Python 3 and try again.
pause
exit /b 1

:CHECKPY
if not exist "%~dp0desktop_manager.py" (
  echo ERROR: desktop_manager.py was not found in this folder.
  pause
  exit /b 1
)

"%PYEXE%" -c "import pystray, PIL" >nul 2>nul
if errorlevel 1 (
  echo Installing tray manager requirements...
  "%PYEXE%" -m pip install -r "%~dp0requirements-desktop.txt"
  if errorlevel 1 (
    echo ERROR: Could not install tray manager requirements.
    pause
    exit /b 1
  )
)

REM Launch with python.exe hidden; pythonw.exe is not required.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$script=Join-Path '%~dp0' 'desktop_manager.py'; Start-Process -FilePath '%PYEXE%' -ArgumentList ('"' + $script + '"') -WindowStyle Hidden"
if errorlevel 1 (
  echo ERROR: Could not start the tray manager.
  pause
  exit /b 1
)
exit /b 0
