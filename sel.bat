@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Latest trade-date stock selection (post-close confirm)
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set PY=python
"%PY%" scripts\sel_today.py %*
echo %cmdcmdline% | findstr /i /c:"%~nx0" >nul && pause
