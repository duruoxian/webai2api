@echo off
setlocal
call "%~dp0build-exe.cmd" release
exit /b %errorlevel%
