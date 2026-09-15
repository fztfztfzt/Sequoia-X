@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Sequoia-X 主入口：先清掉端口上的旧实例（Windows 允许重复绑定，旧进程会霸占端口），
rem 再启动 Web 控制台 http://127.0.0.1:8765
set "PORT=8765"
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:":%PORT% .*LISTENING"') do taskkill /f /pid %%p >nul 2>&1
timeout /t 1 /nobreak >nul
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set PY=python
"%PY%" backtest_web.py %*
echo %cmdcmdline% | findstr /i /c:"%~nx0" >nul && pause
