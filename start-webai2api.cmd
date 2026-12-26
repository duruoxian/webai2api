@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "pythonw=.venv\Scripts\pythonw.exe"
if not exist "%pythonw%" set "pythonw=.venv-p0\Scripts\pythonw.exe"
if not exist "%pythonw%" (
    echo Python 3.12 environment missing. Check .venv or .venv-p0.
    exit /b 1
)
rem Use the windowless desktop entry point and its own local data.
set "WAPI_DATA_DIR="
set "WAPI_INTERNAL_TOKEN="
set "WEBAI2API_PORT=8800"
start "" /b "%pythonw%" "%~dp0run.py"
