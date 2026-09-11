@echo off
chcp 65001 >nul
cd /d "%~dp0"

rem ===== Sequoia-X one-shot setup for a new PC =====

where python >nul 2>nul
if errorlevel 1 (
    echo [ERROR] python not found. Install Python 3.10+ first with "Add python.exe to PATH".
    pause
    exit /b 1
)

where uv >nul 2>nul
if errorlevel 1 (
    echo [SETUP] uv not found, installing ...
    python -m pip install -U uv
    if errorlevel 1 (
        echo [ERROR] uv install failed. Run manually: python -m pip install -U uv
        pause
        exit /b 1
    )
)

echo [SETUP] uv sync - installing dependencies ...
uv sync --extra dev
if errorlevel 1 (
    echo [ERROR] dependency install failed, check network and retry.
    pause
    exit /b 1
)

if not exist .env (
    copy .env.example .env >nul
    echo [SETUP] .env created from template - edit it to fill push config.
) else (
    echo [SETUP] .env already exists, skipped.
)

echo.
echo [SETUP] Done! Next steps:
echo   1. Edit .env to fill push config.
echo   2. Restore data (choose one):
echo      a. Copy from backup: data\sequoia_v2.db + watchlist.txt + industry_map.json + market_cap.json
echo      b. Double-click backfill.bat for full backfill (~12 min, base K-line only).
echo   3. Double-click sync.bat to verify the daily flow.
echo.
pause
