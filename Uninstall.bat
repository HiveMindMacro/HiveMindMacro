@echo off
cd /d "%~dp0"
title Uninstall Hive Mind
echo This removes Hive Mind from this folder:
echo   "%~dp0"
echo.
echo Everything inside it is deleted, including your settings, profiles and snapshots.
echo Nothing outside this folder was installed, so nothing else needs removing.
echo.
tasklist /fi "WINDOWTITLE eq Hive Mind" | find /i "pythonw" >nul && (
  echo Hive Mind is still open. Close it first, then run this again.
  pause
  exit /b 1
)
set /p ok=Type YES to uninstall:
if /i not "%ok%"=="YES" (
  echo Cancelled. Nothing was removed.
  pause
  exit /b 0
)
rem "Open when Windows starts" (Settings > Windows) left a shortcut in the Startup folder
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Hive Mind.lnk" 2>nul
set "dir=%~dp0"
cd /d "%TEMP%"
rem The folder can't delete itself while this script runs from it, so a second window finishes the job.
start "" /min cmd /c "timeout /t 2 >nul & rd /s /q ""%dir%"""
echo Hive Mind is being removed. You can close this window.
exit /b 0
