@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe (
  echo Setting up Python environment...
  rem Python 3.14 when it's there: the AI models' package isn't made for newer Python yet (Python_Fix.bat)
  py -3.14-64 -c "import sys" >nul 2>&1 && (py -3.14-64 -m venv .venv) || (py -3 -m venv .venv)
  .venv\Scripts\python.exe -m pip install -r requirements.txt
)
start "" .venv\Scripts\pythonw.exe main.py
