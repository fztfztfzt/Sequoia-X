"""强市分支追高保护消融：现行(无保护) vs ret20上限40% vs J上限50 vs 两者叠加。

背景：300014 2024-10-08 ret20>+80% 被强市分支追入，浮亏 -32.7% 拿 335 天。
结果追加写 data/strong_guard_20260908.txt；每次运行自动记录台账。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import socket
socket.setdefaulttimeout(20.0)

import sys

from sequoia_x.backtest.presets import make_final_v7, apply_variant
from sequoia_x.backtest.metrics import summarize

OUT = "data/strong_guard_20260908.txt"

VARIANTS = [
    ("现行(无保护)", 0.0, 0.0),
    ("ret20≤40%", 0.40, 0.0),
    ("J≤50", 0.0, 50.0),
    ("ret20≤40%+J≤50", 0.40, 50.0),
    ("ret20≤60%+J≤80", 0.60, 80.0),
]

WINDOWS = [
    ("2026-07-06", "2026-09-04", "7-9月"),
    ("2026-03-02", "2026-09-04", "3-9月"),
    ("2025-09-01", "2026-09-04", "1年"),
    ("2024-09-01", "2026-09-04", "2年"),
]


def main() -> None:
    w = int(sys.argv[1])
    start, end, tag = WINDOWS[w]
    with open(OUT, "a", encoding="utf-8") as f:
        for label, ret_max, j_max in VARIANTS:
            bt = make_final_v7(start, end)
            apply_variant(bt, strong_ret20_max=ret_max, strong_j_max=j_max)
            bt.record_label = f"强市保护{label}/{tag}"
            r = bt.run()
            s = summarize(r["nav_curve"], r["trades"], bt.init_cash)
            f.write(
                f"{tag}  {label:<16}  {s['ret']*100:+8.2f}%  {s['mdd']:7.2f}%  "
                f"{s['n']:>3}笔  胜率{s['wr']:5.1f}%\n"
            )
            f.flush()
        f.write(f"{tag} DONE\n")


if __name__ == "__main__":
    main()
