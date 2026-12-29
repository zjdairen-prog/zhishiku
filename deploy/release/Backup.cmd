@echo off
setlocal
"%~dp0OHKB.exe" backup
set "status=%ERRORLEVEL%"
pause
exit /b %status%
