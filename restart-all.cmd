@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0restart-all.ps1"
if errorlevel 1 (
  echo.
  echo Restart failed. Check the messages above and the log files in .run.
  pause
)
