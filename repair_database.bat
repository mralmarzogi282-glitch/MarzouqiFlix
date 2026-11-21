@echo off
setlocal
cd /d "%~dp0"
python repair_database.py
if errorlevel 1 (
  echo.
  echo فشل الإصلاح. تأكد من إيقاف التطبيق ثم أعد المحاولة.
)
pause
