"""深跌判定对比：现行60日最高 vs 90近峰±10 vs 90近峰±10+峰值后J曾≥50（非首个B1）。

结果追加写 data/dd_peak_j50_20260908.txt。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import socket
socket.setdefaulttimeout(20.0)

import sys

import backtest_score_base as m

OUT = "data/dd_peak_j50_20260908.txt"

VARIANTS = [
    ("60日最高(现行)", 60, 0, False),
    ("90近峰±10", 90, 10, False),
    ("90近峰±10+J50", 90, 10, True),
    ("90近峰±5+J50", 90, 5, True),
]

WINDOWS = [
    ("2026-07-06", "2026-09-04", "7-9月"),
    ("2026-03-02", "2026-09-04", "3-9月"),
    ("2025-09-01", "2026-09-04", "1年"),
]


def main() -> None:
    w = int(sys.argv[1])
    start, end, tag = WINDOWS[w]
    bt = m.make_bt(start, end)
    bt.partial_profit = 0.0
    with open(OUT, "a", encoding="utf-8") as f:
        for label, win, peak, j50 in VARIANTS:
            bt.buy_filter_dd_win = win
            bt.buy_filter_dd_peak = peak
            bt.buy_filter_dd_peak_j50 = j50
            bt._b1_state = {}
            r = m.run_once(bt, "36f")
            f.write(
                f"{tag}  {label:<14}  {r['ret']*100:+8.2f}%  {r['mdd']:7.2f}%  "
                f"{r['n']:>3}笔  胜率{r['wr']:5.1f}%\n"
            )
            f.flush()
        f.write(f"{tag} DONE\n")


if __name__ == "__main__":
    main()
