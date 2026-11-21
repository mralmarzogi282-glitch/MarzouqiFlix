@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"
chcp 65001 >nul
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -X utf8 "%~dp0restore_database.py"
    set "RESTORE_EXIT=!ERRORLEVEL!"
) else (
    where py >nul 2>nul
    if not errorlevel 1 (
        py -3 -X utf8 "%~dp0restore_database.py"
        set "RESTORE_EXIT=!ERRORLEVEL!"
    ) else (
        python -X utf8 "%~dp0restore_database.py"
        set "RESTORE_EXIT=!ERRORLEVEL!"
    )
)
echo.
if not "!RESTORE_EXIT!"=="0" echo لم تكتمل الاستعادة؛ راجع الرسائل أعلاه ولا تحذف النسخ المحفوظة.
pause
exit /b !RESTORE_EXIT!
