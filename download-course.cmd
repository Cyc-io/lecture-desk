@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0" || exit /b 1
set "DESK=%CD%"
if exist ".venv\Scripts\python.exe" goto run
if exist ".git\" goto missing
if not exist ".git" goto missing
for /f "delims=" %%G in ('git rev-parse --path-format^=absolute --git-common-dir 2^>nul') do for %%D in ("%%G\..") do set "DESK=%%~fD"
if not exist "%DESK%\.venv\Scripts\python.exe" goto missing
:run
"%DESK%\.venv\Scripts\python.exe" -X utf8 -m replay_companion.offline_video --profile "%DESK%\data\browser_profile" --choose
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%
:missing
echo 请先启动 Lecture Desk 安装依赖并打开专用浏览器。
pause
exit /b 1
