@echo off
rem Scheduled-task entry: full-market daily sync, log appended to data\full_sync_latest.log
cd /d E:\Work\Sequoia-X
.venv\Scripts\python.exe main.py --full-sync >> data\full_sync_latest.log 2>&1
