@echo off
cd /d "%~dp0"
title Uninstall Hive Mind
rem Only ever delete Hive Mind's own folder: not a whole drive, not a folder this file was copied to.
set "own=1"
if "%~p0"=="\" set "own="
if not exist "%~dp0main.py" set "own="
if not exist "%~dp0hivemind\version.json" set "own="
if not defined own (
  echo This isn't Hive Mind's own folder, so nothing was removed. Delete Hive Mind's files by hand.
  pause
  exit /b 1
)
echo This removes Hive Mind from this folder:
echo   "%~dp0"
echo.
echo Everything inside it is deleted, including your settings, profiles and snapshots.
echo If Python_Fix.bat installed Python 3.14 or the Visual C++ runtime, those stay on your PC.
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
rem /v:on and exclamation marks: that window fills the folder in after it has split up the line, so a space, an and-sign
rem or brackets in the folder's name can't turn it into another folder.
start "" /min cmd /v:on /c "timeout /t 2 >nul & rd /s /q "!dir!""
echo Hive Mind is being removed. You can close this window.
exit /b 0
