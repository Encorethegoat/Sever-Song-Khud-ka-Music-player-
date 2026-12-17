@echo off
title Squad Beats
cd /d "%~dp0"

echo.
echo  ========================================
echo         SQUAD BEATS - LAUNCHER
echo  ========================================
echo.

:: 1. Auto-detect Python 3
set "PY_CMD="
where py >nul 2>&1 && (
    py -3 --version >nul 2>&1 && set "PY_CMD=py -3"
)
if not defined PY_CMD (
    where python >nul 2>&1 && (
        python --version >nul 2>&1 && set "PY_CMD=python"
    )
)
if not defined PY_CMD (
    if exist "%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe" (
        set "PY_CMD=%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
    )
)
if not defined PY_CMD (
    echo [!] Python 3 was not found on this PC.
    echo     Install Python from https://www.python.org/downloads/ and check "Add Python to PATH".
    pause
    exit /b 1
)

echo [*] Using Python: %PY_CMD%

:: 2. Create Desktop Shortcut with Squirtle Icon on first run
if not exist "%~dp0.shortcut_created" (
    call "%~dp0Create_Squirtle_Shortcut.bat" silent >nul 2>&1
    echo ok>"%~dp0.shortcut_created"
)

:: 3. Install dependencies automatically if missing
%PY_CMD% -c "import fastapi, uvicorn, httpx, yt_dlp" >nul 2>&1
if errorlevel 1 (
    echo [*] First-time setup: installing required packages...
    %PY_CMD% -m pip install --upgrade pip >nul 2>&1
    %PY_CMD% -m pip install -r "%~dp0backend\requirements.txt"
    if errorlevel 1 (
        echo [!] Package installation failed. Check your internet connection.
        pause
        exit /b 1
    )
)

echo [*] Starting server at http://127.0.0.1:8000 ...
echo [*] Opening browser automatically. Keep this window open while listening.
echo.

:: Open browser after short delay
start "" cmd /c "timeout /t 2 /nobreak >nul & start http://127.0.0.1:8000"

:: Launch server
%PY_CMD% "%~dp0backend\server.py"
pause
