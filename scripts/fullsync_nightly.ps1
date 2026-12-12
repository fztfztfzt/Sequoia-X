# 每晚 22:00 全市场同步入口（Windows 计划任务 SequoiaX-FullSync-Nightly 调用）。
# 独立于 MyFlicker 会话运行：会话退出/回合结束不会终止本进程。
Set-Location E:\Work\Sequoia-X
$d = Get-Date -Format 'yyyyMMdd'
cmd /c ".venv\Scripts\python.exe main.py --full-sync > log\fullsync_nightly_$d.log 2> log\fullsync_nightly_$d.err.log"

# 导出上一个自然月的行情快照到 data/incremental/monthly/（git 同步节奏：每月一次）
# 幂等：快照字节稳定，同月重复执行不产生新提交；月初首次运行补上上月完整数据
$prev = (Get-Date).AddMonths(-1).ToString('yyyy-MM')
& .\.venv\Scripts\python.exe scripts\export_incremental.py --month $prev 2>> "log\fullsync_export.err.log"

# 有新月份快照才提交推送：只提交 data/incremental/ 路径（不带上其他未提交改动）
git add -- data/incremental/
git diff --cached --quiet -- data/incremental/
if ($LASTEXITCODE -ne 0) {
    git commit -m "data: 行情月快照 $d" -- data/incremental/ 2>> "log\fullsync_git.err.log"
    git push origin master 2>> "log\fullsync_git.err.log"
}
