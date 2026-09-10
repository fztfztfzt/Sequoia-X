"""规则消融回测：以最终配置（36f+无分批+全部过滤）为基准，逐项关闭单一规则。

用于确认每条规则的独立贡献与策略正确性。
结果追加写 data/ablation_20260907.txt。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import socket
socket.setdefaulttimeout(20.0)

import sys

import backtest_score_base as m

OUT = "data/ablation_20260907.txt"

# (标签, 覆盖项)
VARIANTS = [
    ("最终配置", None),
    ("36f→36评分", {"score_mode": "36"}),
    ("加分批止盈", {"partial": True}),
    ("关深跌过滤", {"buy_filter": 0}),
    ("关放量排除", {"vol_spike_ma": 0.0}),
    ("关强市强势方向", {"index_strong_buy": False}),
    ("关月末盈利清仓", {"monthly_profit_clear": False}),
    ("关前高B1跳过", {"skip_first_b1_after_high": False}),
]

WINDOWS = [
    ("2026-07-06", "2026-09-04", "7-9月"),
    ("2026-03-02", "2026-09-04", "3-9月"),
]


def main() -> None:
    w = int(sys.argv[1])
    start, end, tag = WINDOWS[w]
    bt = m.make_bt(start, end)
    with open(OUT, "a", encoding="utf-8") as f:
        for label, overrides in VARIANTS:
            if overrides is None:
                overrides = {}
            mode = overrides.get("score_mode", "36f")
            bt.partial_profit = 0.08 if overrides.get("partial") else 0.0
            bt.buy_filter = overrides.get("buy_filter", 3)
            bt.vol_spike_ma = overrides.get("vol_spike_ma", 1.2)
            bt.index_strong_buy = overrides.get("index_strong_buy", True)
            bt.monthly_profit_clear = overrides.get("monthly_profit_clear", True)
            bt.skip_first_b1_after_high = overrides.get("skip_first_b1_after_high", True)
            bt._b1_state = {}
            r = m.run_once(bt, mode)
            f.write(
                f"{tag}  {label:<10}  {r['ret']*100:+8.2f}%  {r['mdd']:7.2f}%  "
                f"{r['n']:>3}笔  胜率{r['wr']:5.1f}%\n"
            )
            f.flush()
        f.write(f"{tag} DONE\n")


if __name__ == "__main__":
    main()
