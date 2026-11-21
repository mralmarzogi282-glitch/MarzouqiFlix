@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
chcp 65001 >nul
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -X utf8 "%~dp0backup_database.py"
    set "BACKUP_EXIT=!ERRORLEVEL!"
) else (
    where py >nul 2>nul
    if not errorlevel 1 (
        py -3 -X utf8 "%~dp0backup_database.py"
        set "BACKUP_EXIT=!ERRORLEVEL!"
    ) else (
        python -X utf8 "%~dp0backup_database.py"
        set "BACKUP_EXIT=!ERRORLEVEL!"
    )
)
exit /b !BACKUP_EXIT!
