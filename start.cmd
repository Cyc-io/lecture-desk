@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3.12 -m venv .venv || goto fail
)
set "PY=.venv\Scripts\python.exe"
if not exist ".venv\ready.txt" goto setup
fc /b requirements.txt .venv\ready.txt >nul || goto setup
goto web
:setup
"%PY%" -m pip install -r requirements.txt || goto fail
copy /y requirements.txt .venv\ready.txt >nul
:web
if not exist node_modules\.ready goto install
fc /b package-lock.json node_modules\.ready >nul || goto install
goto run
:install
call npm.cmd ci --prefix . --ignore-scripts --no-fund --no-audit || goto fail
copy /y package-lock.json node_modules\.ready >nul
:run
if /i "%~1"=="--smoke" (
  "%PY%" -X utf8 smoke.py || goto fail
  exit /b 0
)
"%PY%" -X utf8 -m replay_companion %* || goto fail
exit /b 0
:fail
echo Check Python 3.12, Node.js 24 and the error above.
pause
exit /b 1
