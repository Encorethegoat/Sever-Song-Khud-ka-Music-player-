@echo off
title Squad Beats - Desktop GUI
cd /d "%~dp0"

set "PY_CMD="
where py >nul 2>&1 && (py -3 --version >nul 2>&1 && set "PY_CMD=py -3")
if not defined PY_CMD (where python >nul 2>&1 && (python --version >nul 2>&1 && set "PY_CMD=python"))
if not defined PY_CMD (
    if exist "%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe" (
        set "PY_CMD=%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
    )
)
if not defined PY_CMD (
    echo [!] Python 3 was not found on this PC.
    echo     Install Python 3 from https://www.python.org/downloads/ and check "Add Python to PATH".
    pause
    exit /b 1
)

%PY_CMD% -c "import fastapi, uvicorn, httpx, certifi, yt_dlp; assert yt_dlp.version.__version__ >= '2026.10'" >nul 2>&1
if errorlevel 1 (
    echo [*] First-time setup: installing required packages...
    %PY_CMD% -m pip install --upgrade -r "%~dp0backend\requirements.txt" certifi
    %PY_CMD% -m pip install pywebview >nul 2>&1
)

%PY_CMD% "%~dp0desktop_app.py"
