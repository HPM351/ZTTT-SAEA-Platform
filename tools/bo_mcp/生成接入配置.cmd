@echo off
setlocal
chcp 65001 >nul
if exist "%~dp0.venv\Scripts\python.exe" goto run
echo 缺少 MCP 环境，请先按同目录 README.md 准备。
pause
exit /b 1
:run
"%~dp0.venv\Scripts\python.exe" -I -B -X utf8 "%~dp0make_client.py"
set "rc=%errorlevel%"
pause
endlocal & exit /b %rc%
