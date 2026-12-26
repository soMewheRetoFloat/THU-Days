@echo off
cd /d "%~dp0" || exit /b 1
call start.cmd --dev
exit /b %errorlevel%
