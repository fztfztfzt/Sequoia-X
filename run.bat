@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Sequoia-X 主入口：可选启动 DSA 研究服务，再清掉 8765 端口上的旧实例，
rem 最后启动 Web 控制台 http://127.0.0.1:8765
set "DSA_DIR=%~dp0services\daily-stock-analysis"
set "DSA_PY=%~dp0.venv-dsa\Scripts\python.exe"
if not defined DSA_PORT set "DSA_PORT=8000"
if exist "%DSA_PY%" if exist "%DSA_DIR%\main.py" (
    powershell -NoProfile -Command "try { $r = Invoke-RestMethod -Uri 'http://127.0.0.1:%DSA_PORT%/api/health' -TimeoutSec 2; if ($r.status -eq 'ok') { exit 0 }; exit 1 } catch { exit 1 }" >nul 2>&1
    if errorlevel 1 (
        echo [DSA] 正在启动研究服务 http://127.0.0.1:%DSA_PORT% ...
        start "Sequoia-X DSA" /min /d "%DSA_DIR%" "%DSA_PY%" -m uvicorn server:app --host 127.0.0.1 --port %DSA_PORT%
        powershell -NoProfile -Command "$url = 'http://127.0.0.1:%DSA_PORT%/api/health'; for ($i = 0; $i -lt 20; $i++) { try { $r = Invoke-RestMethod -Uri $url -TimeoutSec 1; if ($r.status -eq 'ok') { exit 0 } } catch {}; Start-Sleep -Milliseconds 500 }; exit 1" >nul 2>&1
        if errorlevel 1 echo [DSA] 暂未就绪，Sequoia-X 将以降级模式继续启动。
    ) else (
        echo [DSA] 研究服务已在运行。
    )
) else (
    echo [DSA] 未安装独立环境，跳过研究服务；行情、选股和回测不受影响。
    echo [DSA] 安装方法见 README.md 的“单股深度研究”章节。
)
set "PORT=8765"
powershell -NoProfile -Command "$pids = Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique; if ($pids) { Stop-Process -Id $pids -Force -ErrorAction SilentlyContinue }" >nul 2>&1
powershell -NoProfile -Command "Start-Sleep -Seconds 1" >nul 2>&1
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set PY=python
"%PY%" backtest_web.py %*
echo %cmdcmdline% | findstr /i /c:"%~nx0" >nul && pause
