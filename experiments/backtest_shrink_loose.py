"""缩量判定对比：连续3日（现行） vs 近N日中M日缩量（不要求连续）。

结果追加写 data/shrink_loose_20260908.txt；每次运行自动记录台账。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import socket
socket.setdefaulttimeout(20.0)

import sys

from sequoia_x.backtest.presets import make_final_v7, apply_variant
from sequoia_x.backtest.metrics import summarize

OUT = "data/shrink_loose_20260908.txt"

VARIANTS = [
    ("连续3日(现行)", 3, 0),
    ("近4日中3日", 3, 4),
    ("近5日中3日", 3, 5),
    ("近5日中4日", 4, 5),
]

WINDOWS = [
    ("2026-07-06", "2026-09-04", "7-9月"),
    ("2026-03-02", "2026-09-04", "3-9月"),
    ("2025-09-01", "2026-09-04", "1年"),
]


def main() -> None:
    w = int(sys.argv[1])
    start, end, tag = WINDOWS[w]
    with open(OUT, "a", encoding="utf-8") as f:
        for label, days, loose in VARIANTS:
            bt = make_final_v7(start, end)
            apply_variant(bt, j_consec_days=days, j_consec_loose=loose)
            bt.record_label = f"缩量{label}/{tag}"
            r = bt.run()
            s = summarize(r["nav_curve"], r["trades"], bt.init_cash)
            f.write(
                f"{tag}  {label:<10}  {s['ret']*100:+8.2f}%  {s['mdd']:7.2f}%  "
                f"{s['n']:>3}笔  胜率{s['wr']:5.1f}%\n"
            )
            f.flush()
        f.write(f"{tag} DONE\n")


if __name__ == "__main__":
    main()
