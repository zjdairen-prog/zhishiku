@echo off
setlocal
"%~dp0OHKB.exe" stop
set "status=%ERRORLEVEL%"
pause
exit /b %status%
