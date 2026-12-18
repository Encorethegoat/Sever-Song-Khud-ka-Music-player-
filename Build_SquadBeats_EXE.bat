@echo off
title Squad Beats - Windows EXE Builder
cd /d "%~dp0"

echo.
echo  =============================================
echo       SQUAD BEATS - WINDOWS .EXE BUILDER
echo  =============================================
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
    echo [!] Python 3 was not found. Install Python from https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [*] Using Python: %PY_CMD%
echo [*] Installing backend + EXE builder packages...
%PY_CMD% -m pip install --upgrade pip >nul 2>&1
%PY_CMD% -m pip install --upgrade -r "%~dp0backend\requirements.txt" pyinstaller certifi
if errorlevel 1 (
    echo [!] Failed to install core dependencies.
    pause
    exit /b 1
)

echo [*] Installing native GUI engine (pywebview)...
%PY_CMD% -m pip install pywebview >nul 2>&1
if errorlevel 1 (
    echo [*] Note: pywebview wheel not available for this Python version;
    echo     the EXE will automatically use Windows Edge/Chrome native App Window mode.
)

echo.
echo [*] Building standalone SquadBeats.exe (this takes 1-2 minutes)...
echo.

%PY_CMD% -m PyInstaller ^
  --noconfirm ^
  --clean ^
  --onefile ^
  --noconsole ^
  --name "SquadBeats" ^
  --icon "%~dp0assets\squirtle.ico" ^
  --add-data "%~dp0web;web" ^
  --add-data "%~dp0assets;assets" ^
  --collect-data certifi ^
  --hidden-import uvicorn.logging ^
  --hidden-import uvicorn.loops ^
  --hidden-import uvicorn.loops.auto ^
  --hidden-import uvicorn.protocols ^
  --hidden-import uvicorn.protocols.http ^
  --hidden-import uvicorn.protocols.http.auto ^
  --hidden-import uvicorn.protocols.websockets ^
  --hidden-import uvicorn.protocols.websockets.auto ^
  --hidden-import uvicorn.lifespan ^
  --hidden-import uvicorn.lifespan.on ^
  --hidden-import backend.server ^
  --collect-submodules yt_dlp ^
  "%~dp0desktop_app.py"

if errorlevel 1 (
    echo.
    echo [!] Build failed. Check the error output above.
    pause
    exit /b 1
)

if exist "%~dp0dist\SquadBeats.exe" (
    copy /Y "%~dp0dist\SquadBeats.exe" "%~dp0SquadBeats.exe" >nul
    echo.
    echo  =============================================
    echo   [OK] BUILD COMPLETE!
    echo   Your standalone app is ready:
    echo   %~dp0SquadBeats.exe
    echo  =============================================
    echo.
    echo  You can copy SquadBeats.exe to your Desktop and run it
    echo  with a single double-click (no terminal, native GUI window).
    echo.
)

pause
