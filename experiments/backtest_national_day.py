"""国庆日历规则消融：9月末清盈利票后，10-12前（含）是否空仓不买。

冷却区间 = 每年国庆后第一个交易日起，至当年 10-12（含）的全部交易日。
结果追加写 data/national_day_20260908.txt；每次运行自动记录台账。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import socket
socket.setdefaulttimeout(20.0)

import sys

from sequoia_x.backtest.presets import make_final_v7, apply_variant
from sequoia_x.backtest.datasource import load_trade_dates
from sequoia_x.backtest.metrics import summarize

OUT = "data/national_day_20260908.txt"


def cooldown_dates(start: str, end: str) -> set[str]:
    """每年 10 月的交易日中，日期 ≤10-12 的全部设为冷却日（节后观望期）。"""
    return {
        d for d in load_trade_dates(start, end)
        if d[5:7] == "10" and d[8:10] <= "12"
    }


WINDOWS = [
    ("2024-09-01", "2026-09-04", "2年"),
    ("2025-09-01", "2026-09-04", "1年"),
]


def main() -> None:
    w = int(sys.argv[1])
    start, end, tag = WINDOWS[w]
    cd = cooldown_dates(start, end)
    with open(OUT, "a", encoding="utf-8") as f:
        f.write(f"冷却日（{tag}）: {sorted(cd)}\n")
        for label, use in [("现行(无冷却)", False), ("国庆10-12前不买", True)]:
            bt = make_final_v7(start, end)
            if use:
                bt.no_buy_dates = cd
            bt.record_label = f"国庆{label}/{tag}"
            r = bt.run()
            s = summarize(r["nav_curve"], r["trades"], bt.init_cash)
            f.write(
                f"{tag}  {label:<14}  {s['ret']*100:+8.2f}%  {s['mdd']:7.2f}%  "
                f"{s['n']:>3}笔  胜率{s['wr']:5.1f}%\n"
            )
            f.flush()
        f.write(f"{tag} DONE\n\n")


if __name__ == "__main__":
    main()
