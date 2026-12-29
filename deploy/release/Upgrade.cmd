@echo off
setlocal
"%~dp0OHKB.exe" upgrade
set "status=%ERRORLEVEL%"
pause
exit /b %status%
