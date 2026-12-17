@echo off
cd /d "%~dp0"
set "TARGET=%~dp0Start_SquadBeats.bat"
set "ICON=%~dp0assets\squirtle.ico"
set "WORKDIR=%~dp0"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ws = New-Object -ComObject WScript.Shell; " ^
  "$desk = [Environment]::GetFolderPath('Desktop'); " ^
  "$s1 = $ws.CreateShortcut((Join-Path $desk 'Squad Beats.lnk')); " ^
  "$s1.TargetPath = '%TARGET%'; $s1.WorkingDirectory = '%WORKDIR%'; $s1.IconLocation = '%ICON%'; $s1.Save(); " ^
  "$s2 = $ws.CreateShortcut('%~dp0Squad Beats.lnk'); " ^
  "$s2.TargetPath = '%TARGET%'; $s2.WorkingDirectory = '%WORKDIR%'; $s2.IconLocation = '%ICON%'; $s2.Save();"

if /i not "%~1"=="silent" (
    echo.
    echo [OK] Created "Squad Beats" shortcut with the Squirtle icon on your Desktop and in this folder!
    echo      Double-click "Squad Beats" anytime to launch without opening CMD.
    echo.
    pause
)
