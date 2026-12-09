@echo off
setlocal
chcp 65001 >nul
powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0migration\transfer.ps1" -Action import
set "labResult=%ERRORLEVEL%"
pause
exit /b %labResult%
