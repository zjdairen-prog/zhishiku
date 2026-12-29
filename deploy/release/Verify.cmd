@echo off
setlocal
"%~dp0OHKB.exe" verify
set "status=%ERRORLEVEL%"
pause
exit /b %status%
