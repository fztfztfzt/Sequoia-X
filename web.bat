@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Backtest web UI (opens http://127.0.0.1:8765)
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set PY=python
"%PY%" backtest_web.py %*
echo %cmdcmdline% | findstr /i /c:"%~nx0" >nul && pause
