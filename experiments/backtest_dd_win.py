"""深跌回撤窗口对比：60日 vs 90日 vs 120日（2026-09-08，浙江永强案例触发）。

最终配置下仅切换 buy_filter_dd_win，结果追加写 data/dd_win_20260908.txt。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import socket
socket.setdefaulttimeout(20.0)

import sys

import backtest_score_base as m

OUT = "data/dd_win_20260908.txt"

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
        for win in (60, 90, 120):
            bt.buy_filter_dd_win = win
            bt._b1_state = {}
            r = m.run_once(bt, "36f")
            f.write(
                f"{tag}  回撤窗口{win:>3}日  {r['ret']*100:+8.2f}%  {r['mdd']:7.2f}%  "
                f"{r['n']:>3}笔  胜率{r['wr']:5.1f}%\n"
            )
            f.flush()
        f.write(f"{tag} DONE\n")


if __name__ == "__main__":
    main()
