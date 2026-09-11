@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Intraday pre-scan (~14:50 buy decision)
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set PY=python
"%PY%" scripts\intraday_scan.py %*
echo %cmdcmdline% | findstr /i /c:"%~nx0" >nul && pause
