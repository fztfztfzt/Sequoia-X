"""长假顺延清仓消融：月末（9/30）清盈利票 vs 持有过节、节后首日清仓。

背景：节后路径统计显示节后首个交易日相对节前最后收盘「大概率上涨」
（自选池 2021-2025 全样本上涨占比 56.8%，4 只持仓历史首日上涨率 60~80%），
用户据此提出把月末清仓推迟到节后首日。本脚本量化该改动的收益/回撤影响。

三臂：
  基准      —— 定档 V7（每月最后交易日盈利清仓，国庆即 9/30 卖）
  节后首日  —— hold_through_holiday=True，清仓顺延到节后首日，当天不买入
  节后首日+买 —— 同上，但清仓日允许同日买入（卖出资金当日可用）

用法：python experiments/backtest_holiday_clear.py <窗口序号 0|1>
结果追加写 data/holiday_clear_20260922.txt
"""

import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

socket.setdefaulttimeout(20.0)

from sequoia_x.backtest.datasource import load_trade_dates  # noqa: E402
from sequoia_x.backtest.metrics import summarize  # noqa: E402
from sequoia_x.backtest.presets import make_final_v7  # noqa: E402

OUT = "data/holiday_clear_20260922.txt"

WINDOWS = [
    ("2024-09-01", "2026-09-21", "2年"),
    ("2025-09-01", "2026-09-21", "1年"),
]

ARMS = [
    ("基准(月末清仓)", {}),
    ("节后首日清仓", {"hold_through_holiday": True}),
    ("节后首日清仓+同日买", {"hold_through_holiday": True, "holiday_clear_allow_buy": True}),
]


def main() -> None:
    w = int(sys.argv[1])
    start, end, tag = WINDOWS[w]
    with open(OUT, "a", encoding="utf-8") as f:
        for label, overrides in ARMS:
            bt = make_final_v7(start, end)
            for k, v in overrides.items():
                setattr(bt, k, v)
            bt.record_label = f"长假清仓/{label}/{tag}"
            r = bt.run()
            s = summarize(r["nav_curve"], r["trades"], bt.init_cash)
            extra = ""
            if overrides:
                extra = f"  顺延清仓日={sorted(bt.holiday_clear_dates)}"
            f.write(
                f"{tag}  {label:<20}  {s['ret']*100:+8.2f}%  {s['mdd']:7.2f}%  "
                f"{s['n']:>3}笔  胜率{s['wr']:5.1f}%{extra}\n"
            )
            f.flush()
        f.write(f"{tag} DONE\n\n")


if __name__ == "__main__":
    main()
