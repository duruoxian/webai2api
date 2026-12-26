@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist "webai2api.exe" (
    echo Please fully extract the desktop ZIP first.
    pause
    exit /b 1
)
start "" /wait "%~dp0webai2api.exe" --update-desktop
exit /b %errorlevel%
