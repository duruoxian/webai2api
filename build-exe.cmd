@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "python=.venv\Scripts\python.exe"
if not exist "%python%" set "python=.venv-p0\Scripts\python.exe"
if not exist "%python%" (
    echo Python 3.12 environment missing. Check .venv or .venv-p0.
    exit /b 1
)
rem Never build on top of a portable installation and its data directory.
set "out=artifacts\win64-%RANDOM%-%RANDOM%"
mkdir "%out%" || exit /b 1
"%python%" -m PyInstaller webai2api.spec --distpath "%out%\dist" --workpath "%out%\build" || exit /b 1
set "app=%out%\dist\webai2api"
"%python%" -c "import shutil,sys; shutil.copyfile('scripts/usage.txt',sys.argv[1]+'/'+'\u4f7f\u7528\u8bf4\u660e.txt')" "%app%" || exit /b 1
copy /y "scripts\update-desktop.cmd" "%app%\update-desktop.cmd" >nul || exit /b 1
"%python%" scripts\gen_bundle.py --dir "%app%" --archive-root webai2api || exit /b 1
"%python%" scripts\gen_bundle.py --dir "%app%" --verify || exit /b 1
echo Built "%app%\webai2api.exe"
if /i not "%~1"=="release" exit /b 0
set "zip=%out%\webai2api-win64.zip"
"%python%" -m zipfile -c "%zip%" "%app%" || exit /b 1
"%python%" scripts\gen_bundle.py --zip "%zip%" --archive-root webai2api || exit /b 1
"%python%" scripts\gen_bundle.py --zip "%zip%" --verify || exit /b 1
echo Verified "%zip%"
