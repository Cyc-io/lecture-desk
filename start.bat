@echo off
setlocal EnableExtensions
chcp 65001 >nul
title Lecture Desk - 课堂实录
cd /d "%~dp0"

set "PY=.venv\Scripts\python.exe"
if exist "%PY%" goto check_py_deps

echo [初始化] 正在创建 Python 虚拟环境 (.venv)...
py -3.12 --version >nul 2>&1
if not errorlevel 1 (
  py -3.12 -m venv .venv
  goto check_venv_created
)
py -3 --version >nul 2>&1
if not errorlevel 1 (
  py -3 -m venv .venv
  goto check_venv_created
)
python --version >nul 2>&1
if not errorlevel 1 (
  python -m venv .venv
  goto check_venv_created
)
echo [错误] 未检测到可用的 Python，请先安装 Python 3.12 (x64) 并勾选 Add to PATH。
goto fail

:check_venv_created
if not exist "%PY%" (
  echo [错误] 创建 .venv 虚拟环境失败，请检查 Python 安装是否完整。
  goto fail
)

:check_py_deps
"%PY%" -c "import sys,struct;sys.exit(not (struct.calcsize('P')==8 and (3,11)<=sys.version_info[:2]<=(3,13)))"
if errorlevel 1 (
  echo [错误] 请安装 64 位 Python 3.12，将旧 .venv 改名后重新启动。
  goto fail
)
if not exist ".venv\ready.txt" goto install_py
fc /b requirements.txt .venv\ready.txt >nul 2>&1
if errorlevel 1 goto install_py
"%PY%" -c "import sherpa_onnx,websockets.sync.client,av,pyaudiowpatch,docx,PIL" >nul 2>&1
if not errorlevel 1 goto check_web_deps

:install_py
echo [1/2] 正在安装或更新 Python 依赖（首次运行需要联网）...
"%PY%" -m pip install -r requirements.txt
if errorlevel 1 goto fail
copy /y requirements.txt .venv\ready.txt >nul

:check_web_deps
if not exist "node_modules\.ready" goto install_web
fc /b package-lock.json node_modules\.ready >nul 2>&1
if errorlevel 1 goto install_web
if exist "node_modules\katex\dist\katex.min.js" if exist "node_modules\markdown-it\dist\browser\markdown-it.umd.min.js" goto run_app

:install_web
where npm.cmd >nul 2>&1
if errorlevel 1 (
  echo [错误] 未检测到 Node.js / npm，请先安装 Node.js 24 后重试。
  goto fail
)
echo [2/2] 正在安装前端离线渲染依赖 (KaTeX / markdown-it)...
call npm.cmd ci --prefix . --ignore-scripts --no-fund --no-audit
if errorlevel 1 goto fail
copy /y package-lock.json node_modules\.ready >nul

:run_app
if /i "%~1"=="--smoke" (
  "%PY%" -X utf8 smoke.py
  if errorlevel 1 goto fail
  exit /b 0
)
echo.
echo 正在启动 Lecture Desk 课堂实录控制台，稍后将自动打开浏览器...
echo 提示：退出前请先在页面点击「停止录制」，再按 Ctrl+C 结束服务。
echo.
"%PY%" -X utf8 -m replay_companion %*
if errorlevel 1 goto fail
exit /b 0

:fail
echo.
echo 启动失败，请查看上方报错信息（需 Windows 10/11、Python 3.12、Node.js 24，首次启动需联网）。
pause
exit /b 1
