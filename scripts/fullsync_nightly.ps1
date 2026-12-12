# 每晚 22:00 全市场同步入口（Windows 计划任务 SequoiaX-FullSync-Nightly 调用）。
# 独立于 MyFlicker 会话运行：会话退出/回合结束不会终止本进程。
Set-Location E:\Work\Sequoia-X
$d = Get-Date -Format 'yyyyMMdd'
cmd /c ".venv\Scripts\python.exe main.py --full-sync > log\fullsync_nightly_$d.log 2> log\fullsync_nightly_$d.err.log"

# 同步完成后导出当日行情增量到 data/incremental/（CSV.gz，约 227KB/日，纳入 git）
& .\.venv\Scripts\python.exe scripts\export_incremental.py 2>> "log\fullsync_export.err.log"
