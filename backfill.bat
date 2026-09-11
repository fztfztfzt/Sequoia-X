@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Full historical K-line backfill (~12 min)
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set PY=python
"%PY%" main.py --backfill %*
echo %cmdcmdline% | findstr /i /c:"%~nx0" >nul && pause
