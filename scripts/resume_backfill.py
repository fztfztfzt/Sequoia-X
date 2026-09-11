"""回填断点续传监控脚本。

baostock 数据端口(10030)不可达时自动等待探测，恢复后自动重跑回填，
直到某次回填日志出现「失败: 0」且处理完所有股票为止。
运行：python resume_backfill.py
"""

import re
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

HOST = "www.baostock.com"
PORT = 10030
PROBE_INTERVAL = 30   # 端口探测间隔（秒）
RETRY_DELAY = 60      # 一次回填未完成后的等待（秒）
REPO = Path(__file__).resolve().parent
DB = REPO / "data" / "sequoia_v2.db"


def probe() -> bool:
    try:
        with socket.create_connection((HOST, PORT), timeout=8):
            return True
    except OSError:
        return False


def stored_symbols() -> int:
    with sqlite3.connect(DB) as conn:
        return conn.execute("SELECT COUNT(DISTINCT symbol) FROM stock_daily").fetchone()[0]


def main() -> None:
    print(f"[monitor] 监控 {HOST}:{PORT}，当前已入库 {stored_symbols()} 只", flush=True)
    while True:
        if not probe():
            print(f"[monitor] {HOST}:{PORT} 不可达，{PROBE_INTERVAL}s 后重试", flush=True)
            time.sleep(PROBE_INTERVAL)
            continue

        print(f"[monitor] 端口恢复，启动回填...", flush=True)
        result = subprocess.run(
            [sys.executable, "main.py", "--backfill"],
            cwd=REPO,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        out = result.stdout + result.stderr
        m = re.search(r"回填完成 — 成功: (\d+) \| 跳过: (\d+) \| 失败: (\d+)", out)
        done = bool(m) and int(m.group(3)) == 0 and (int(m.group(1)) + int(m.group(2))) > 0
        now = stored_symbols()
        print(f"[monitor] 回填进程退出码 {result.returncode}，完成={done}，当前已入库 {now} 只", flush=True)
        if done:
            print("[monitor] 全部股票处理完毕，退出", flush=True)
            return
        print(f"[monitor] 未完成，{RETRY_DELAY}s 后继续探测", flush=True)
        time.sleep(RETRY_DELAY)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("[monitor] 手动终止")
