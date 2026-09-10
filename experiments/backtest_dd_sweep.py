"""深跌阈值扫描：距60日高回撤门槛 10%~30%（现行 25%），其余为定档配置。

每次运行自动记录到回测台账（data/backtest_records.md）。
结果同时写 data/dd_threshold_sweep_20260908.txt。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import socket
socket.setdefaulttimeout(20.0)

import sys

from sequoia_x.backtest.presets import make_final_v7, apply_variant
from sequoia_x.backtest.metrics import summarize

OUT = "data/dd_threshold_sweep_20260908.txt"

THRESHOLDS = [0.10, 0.15, 0.20, 0.25, 0.30]

WINDOWS = [
    ("2026-07-06", "2026-09-04", "7-9月"),
    ("2026-03-02", "2026-09-04", "3-9月"),
    ("2025-09-01", "2026-09-04", "1年"),
]


def main() -> None:
    w = int(sys.argv[1])
    start, end, tag = WINDOWS[w]
    with open(OUT, "a", encoding="utf-8") as f:
        for dd in THRESHOLDS:
            bt = make_final_v7(start, end)
            apply_variant(bt, buy_filter_dd=dd)
            bt.record_label = f"深跌阈值{int(dd*100)}%/{tag}"
            r = bt.run()
            s = summarize(r["nav_curve"], r["trades"], bt.init_cash)
            f.write(
                f"{tag}  阈值{int(dd*100):>2}%  {s['ret']*100:+8.2f}%  {s['mdd']:7.2f}%  "
                f"{s['n']:>3}笔  胜率{s['wr']:5.1f}%  月末清仓{s['reasons'].get('月末盈利清仓', 0)}笔\n"
            )
            f.flush()
        f.write(f"{tag} DONE\n")


if __name__ == "__main__":
    main()
