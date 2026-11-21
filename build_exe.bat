@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if not exist .venv\Scripts\python.exe (
  py -3 -m venv .venv
  if errorlevel 1 goto failed
)
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-desktop.txt
if errorlevel 1 goto failed
rem Build a portable onedir app; keep templates/static/data beside the EXE.
.venv\Scripts\pyinstaller.exe --noconfirm --clean --windowed --onedir --name MarzouqiFlix desktop_manager.py
if errorlevel 1 goto failed
if exist templates xcopy templates dist\MarzouqiFlix\templates /E /I /Y >nul
if exist static xcopy static dist\MarzouqiFlix\static /E /I /Y >nul
if exist data if not exist dist\MarzouqiFlix\data mkdir dist\MarzouqiFlix\data
if exist .env.example copy /Y .env.example dist\MarzouqiFlix\.env.example >nul
if not exist dist\MarzouqiFlix\VERSION echo 1.0.0>dist\MarzouqiFlix\VERSION
copy /Y app.py dist\MarzouqiFlix\app.py >nul
for %%F in (*_service.py backup_database.py) do if exist "%%F" copy /Y "%%F" dist\MarzouqiFlix\ >nul
copy /Y requirements.txt dist\MarzouqiFlix\requirements.txt >nul
echo.
echo Build complete: dist\MarzouqiFlix\MarzouqiFlix.exe
echo Copy the complete MarzouqiFlix folder, not only the EXE.
pause
exit /b 0
:failed
echo Build failed. Review the error above.
pause
exit /b 1
