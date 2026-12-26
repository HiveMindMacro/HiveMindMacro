@echo off
cd /d "%~dp0"
rem ready.txt is written when the setup below has finished. A setup that was cut off has none, so it's done again.
if exist .venv\ready.txt if exist .venv\Scripts\pythonw.exe goto run

echo Setting up Python environment...
rem Already set up before ready.txt existed? Then this works and nothing is rebuilt.
call :works || call :newvenv
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt && call :works && goto ready
rem pip failed (no internet?), but what's there already works: start anyway, look again next time
call :works && goto run
echo.
echo The setup didn't finish (see above), so Hive Mind can't start yet.
echo Check that you're online and that Python 3.12 or newer from python.org is installed, then run HiveMind.bat again.
pause
exit /b 1

:ready
echo ok>.venv\ready.txt
:run
rem Looked at until it has worked once here (the app takes ai_ok.txt away when the AI reader stops working)
if not exist .venv\ai_ok.txt call :ai || exit /b 1
start "" .venv\Scripts\pythonw.exe main.py
exit /b 0

:works
.venv\Scripts\python.exe -c "import webview, mss, numpy, PIL, winrt.windows.media.ocr" >nul 2>&1
exit /b %errorlevel%

:ai
rem The AI package doesn't exist for other processors: Hive Mind runs without it there
set "arch=%PROCESSOR_ARCHITECTURE%"
if defined PROCESSOR_ARCHITEW6432 set "arch=%PROCESSOR_ARCHITEW6432%"
if /i not "%arch%"=="AMD64" exit /b 0
call :aiworks && exit /b 0
echo.
echo Hive Mind's AI package doesn't work on this PC yet, and Hive Mind can't run without it.
echo The fix installs what's missing: Python 3.14 and/or Microsoft's Visual C++ runtime.
echo Press a key to start it, or close this window to leave it.
pause
call .\Python_Fix.bat
call :aiworks && exit /b 0
echo.
echo The AI package still doesn't work (see above), so Hive Mind can't start yet.
echo Restart your PC and run HiveMind.bat again.
pause
exit /b 1

:aiworks
.venv\Scripts\python.exe -c "import onnxruntime" >nul 2>&1 || exit /b 1
echo ok>.venv\ai_ok.txt
exit /b 0

:newvenv
rem Python 3.14 when it's there: the AI models' package isn't made for newer Python yet (Python_Fix.bat)
py -3.14-64 -c "import sys" >nul 2>&1 && (py -3.14-64 -m venv --clear .venv) || (py -3 -m venv --clear .venv)
exit /b %errorlevel%
