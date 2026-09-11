@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Run unit tests
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set PY=python
"%PY%" -m pytest -q %*
echo %cmdcmdline% | findstr /i /c:"%~nx0" >nul && pause
