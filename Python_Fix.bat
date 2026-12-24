@echo off
cd /d "%~dp0"
title Hive Mind - Python fix
echo Hive Mind's AI models (Zephyr: Duped's token finder and the field outline) need Python 3.14.
echo Newer Python (3.15) can't run them yet. This makes Hive Mind use Python 3.14:
echo   0. checks first: if they already work, nothing is changed
echo   1. installs the latest Python 3.14 if you don't have it (skipped if you do)
echo   2. rebuilds Hive Mind's own Python folder (.venv) with 3.14 and installs what it needs
echo Your settings are not touched.
echo.

rem The AI package only exists for 64-bit Windows on Intel/AMD processors.
set "arch=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "arch=%PROCESSOR_ARCHITEW6432%"
if /i not "%arch%"=="AMD64" (
  echo This PC's processor is %arch%. The AI models only run on 64-bit Intel/AMD PCs,
  echo so this fix can't help here. Hive Mind still works: it gathers plain Zephyr instead.
  pause
  exit /b 1
)

tasklist /fi "WINDOWTITLE eq Hive Mind" | find /i "pythonw" >nul && (
  echo Hive Mind is still open. Close it first, then run this again.
  pause
  exit /b 1
)

rem ---- 0. Already working? Then nothing to fix (no Python 3.14 install, no rebuild)
if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe -c "import onnxruntime as o, sys; sys.exit(0 if 'DmlExecutionProvider' in o.get_available_providers() else 1)" >nul 2>&1 && (
    echo The AI models already work with the Python Hive Mind uses. Nothing to fix.
    pause
    exit /b 0
  )
)

rem ---- 1. Python 3.14 (64-bit)
call :find314
if defined PY (
  echo [1/2] Python 3.14 is already installed: skipping the install.
) else (
  echo [1/2] Installing the latest Python 3.14 with winget, Windows' own app installer...
  where winget >nul 2>&1 || (
    echo winget isn't on this PC. Install Python 3.14 64-bit yourself from the page that opens
    echo ^(tick "Add python.exe to PATH"^), then run this again.
    start "" https://www.python.org/downloads/
    pause
    exit /b 1
  )
  winget install -e --id Python.Python.3.14 --scope user
  call :find314
)
if not defined PY (
  echo Couldn't find Python 3.14 after installing it. Restart the PC and run this again,
  echo or install it from python.org ^(64-bit, tick "Add python.exe to PATH"^).
  pause
  exit /b 1
)

rem ---- 2. Hive Mind's .venv on Python 3.14
if exist .venv\Scripts\python.exe (
  .venv\Scripts\python.exe -c "import sys; sys.exit(0 if sys.version_info[:2] == (3, 14) and sys.maxsize > 2**32 else 1)" >nul 2>&1 && (
    echo [2/2] Hive Mind already uses Python 3.14: just making sure everything is installed...
    .venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements.txt && echo ok>.venv\ready.txt
    goto check
  )
)
echo [2/2] Rebuilding Hive Mind's Python folder with Python 3.14 ^(about a minute^)...
if exist .venv_old rd /s /q .venv_old
if exist .venv ren .venv .venv_old
%PY% -m venv .venv || goto failed
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements.txt || goto failed
rem HiveMind.bat looks for this: the setup finished
echo ok>.venv\ready.txt
if exist .venv_old rd /s /q .venv_old

:check
echo.
rem The AI package's DLL needs Microsoft's Visual C++ runtime. Most PCs have it from other programs; a fresh laptop
rem didn't ("DLL load failed while importing onnxruntime_pybind11_state", owner 2026-12-18).
.venv\Scripts\python.exe -c "import onnxruntime" >nul 2>&1 || (
  echo The AI package needs Microsoft's Visual C++ runtime, which this PC doesn't have yet.
  where winget >nul 2>&1 && (
    echo Installing it with winget ^(Windows may ask for permission^)...
    winget install -e --id Microsoft.VCRedist.2015+.x64
  ) || (
    echo Opening Microsoft's download: run vc_redist.x64.exe, then run this again.
    start "" https://aka.ms/vs/17/release/vc_redist.x64.exe
    pause
    exit /b 1
  )
  echo.
)
.venv\Scripts\python.exe -c "import onnxruntime as o; ok = 'DmlExecutionProvider' in o.get_available_providers(); print('Done. The AI models can run on your graphics card.' if ok else 'Done, but your graphics card has no DirectX 12 support, so the AI models stay off.')" || (
  echo Done, but the AI package didn't install. Send the text above to the Hive Mind owner.
)
echo Start Hive Mind with HiveMind.bat as usual.
pause
exit /b 0

:failed
echo.
echo Something went wrong ^(see above^). Putting the old Python folder back...
if exist .venv rd /s /q .venv
if exist .venv_old ren .venv_old .venv
echo Nothing changed. Hive Mind works as before.
pause
exit /b 1

:find314
set "PY="
py -3.14-64 -c "import sys" >nul 2>&1 && set "PY=py -3.14-64" && exit /b 0
if exist "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python314\python.exe" && exit /b 0
if exist "%ProgramFiles%\Python314\python.exe" set PY="%ProgramFiles%\Python314\python.exe"
exit /b 0
