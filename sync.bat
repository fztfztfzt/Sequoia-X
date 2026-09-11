@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Daily mode: incremental sync + run strategies + push
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set PY=python
"%PY%" main.py %*
echo %cmdcmdline% | findstr /i /c:"%~nx0" >nul && pause
