@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -X utf8 "%~dp0diagnose_database.py"
    set "DIAG_EXIT=%ERRORLEVEL%"
) else (
    where py >nul 2>nul
    if not errorlevel 1 (
        py -X utf8 "%~dp0diagnose_database.py"
        set "DIAG_EXIT=%ERRORLEVEL%"
    ) else (
        python -X utf8 "%~dp0diagnose_database.py"
        set "DIAG_EXIT=%ERRORLEVEL%"
    )
)
echo.
if not "%DIAG_EXIT%"=="0" echo تعذر إكمال الفحص؛ راجع الرسالة أعلاه.
pause
exit /b %DIAG_EXIT%
