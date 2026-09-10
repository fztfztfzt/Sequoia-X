"""深跌判定方式对比：60日最高价（现行） vs 90日最高价 vs 90日内最近峰值。

峰值定义：±order 日内最高的摆动高点，取窗口内最近的一个。
结果追加写 data/dd_peak_20260908.txt。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import socket
socket.setdefaulttimeout(20.0)

import sys

import backtest_score_base as m

OUT = "data/dd_peak_20260908.txt"

VARIANTS = [
    ("60日最高(现行)", 60, 0),
    ("90日最高", 90, 0),
    ("90日近峰±5", 90, 5),
    ("90日近峰±10", 90, 10),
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
        for label, win, peak in VARIANTS:
            bt.buy_filter_dd_win = win
            bt.buy_filter_dd_peak = peak
            bt._b1_state = {}
            r = m.run_once(bt, "36f")
            f.write(
                f"{tag}  {label:<10}  {r['ret']*100:+8.2f}%  {r['mdd']:7.2f}%  "
                f"{r['n']:>3}笔  胜率{r['wr']:5.1f}%\n"
            )
            f.flush()
        f.write(f"{tag} DONE\n")


if __name__ == "__main__":
    main()
