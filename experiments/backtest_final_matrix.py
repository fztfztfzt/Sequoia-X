"""最终配置（36f 新底 + 无分批止盈）单窗口详细回测。

用法：python backtest_final_matrix.py <窗口序号 0-3>
窗口：0=7-9月 1=3-9月 2=1年 3=2年
结果追加写 data/final_matrix_20260907.txt。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import socket
socket.setdefaulttimeout(20.0)

import sys
from collections import Counter

import backtest_score_base as m

OUT = "data/final_matrix_20260907.txt"
WINDOWS = [
    ("2026-07-06", "2026-09-04", "7-9月"),
    ("2026-03-02", "2026-09-04", "3-9月"),
    ("2025-09-01", "2026-09-04", "1年"),
    ("2024-09-01", "2026-09-04", "2年"),
]


def main() -> None:
    start, end, tag = WINDOWS[int(sys.argv[1])]
    bt = m.make_bt(start, end)
    bt.partial_profit = 0.0
    r = m.run_once(bt, "36f")
    nav = r["nav_curve"]
    trades = r["trades"]
    with open(OUT, "a", encoding="utf-8") as f:
        f.write(f"\n{'=' * 70}\n窗口 {tag}（{start} ~ {end}）\n{'=' * 70}\n")
        f.write(
            f"总收益 {r['ret']*100:+.2f}%  最大回撤 {r['mdd']:.2f}%  "
            f"期末净值 {nav[-1]['nav']:,.0f}  交易 {r['n']} 笔  胜率 {r['wr']:.1f}%\n"
        )
        reasons = dict(Counter(t["reason"] for t in trades))
        f.write(f"卖出原因: {reasons}\n")
        monthly: dict[str, float] = {}
        for n in nav:
            monthly[n["date"][:7]] = n["nav"]
        prev = m.INIT_CASH
        f.write("月度: ")
        for mo in sorted(monthly):
            f.write(f"{mo}:{(monthly[mo]/prev-1)*100:+.1f}%  ")
            prev = monthly[mo]
        f.write("\n")
        f.write(f"{'股票':<8}{'买入日':<12}{'卖出日':<12}{'分数':<6}{'收益%':<8}{'原因'}\n")
        for t in sorted(trades, key=lambda x: x["sell_date"]):
            f.write(
                f"{t['symbol']:<8}{t['buy_date']:<12}{t['sell_date']:<12}"
                f"{t['score']:<6.0f}{t['ret']*100:>+7.1f}%  {t['reason']}\n"
            )
    print(f"{tag} DONE ret={r['ret']*100:+.2f}% mdd={r['mdd']:.2f}% n={r['n']}")


if __name__ == "__main__":
    main()
