"""最新交易日选股（定档 V7 配置，与 sequoia_x/backtest/presets.apply_final_v7 一致）。

用法：python scripts/sel_today.py [YYYY-MM-DD]（缺省 = 数据库最新交易日）
选股链：J<20 + 连续3日缩量(递减且<20日均量) + 深跌过滤(距60日高≥25%)
      + 放量排除(近5日>1.2均量无论涨跌) + 强市日买强势方向 + 36f 评分 + 前高首B1跳过
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sequoia_x.backtest.datasource import load_trade_dates
from sequoia_x.backtest.presets import make_final_v7
from sequoia_x.backtest.records import snapshot_config

DATE = sys.argv[1] if len(sys.argv) > 1 else None  # 缺省用库内最新交易日


def _b1_skip(ind, idx) -> bool:
    """前高后首个 B1 跳过：J 从 ≥50 回落后，首个 B1（J<20+连续3日缩量）跳过，后续 B1 可买。

    与生产 zge_v7._should_skip_b1 逻辑一致，从 K 线历史正向回放状态机。
    """
    was_high = False
    below_started = False
    first_b1_done = False
    vs = ind["volume"]
    for i in range(idx + 1):
        j = ind.iloc[i]["j"]
        if j >= 50:
            was_high = True
        elif was_high:
            below_started = True
            first_b1_done = False
            was_high = False
        if below_started and j < 20 and i >= 3:
            if all(vs.iloc[i - k] < vs.iloc[i - k - 1] for k in range(3)):
                if not first_b1_done:
                    if i == idx:
                        return True
                    first_b1_done = True
    return False


def main() -> None:
    # 定档 V7 配置（含 36f 评分、1.2 放量排除、无强市保护）；start 取近 1 年保证指标窗口充足
    bt = make_final_v7("2025-09-01", "2026-12-31")
    apply_date = DATE or max(load_trade_dates("2025-09-01", "2026-12-31"))

    # 强市判定
    r20 = bt._hs300_ret20(apply_date)
    strong_day = r20 is not None and r20 >= bt.index_max_ret
    print(f"=== {apply_date} 选股（沪深300近20日涨幅 {r20*100 if r20 else 0:+.1f}% → "
          f"{'强市·买强势方向' if strong_day else '弱市·买超卖信号'}） ===")

    if strong_day:
        cands = bt._strong_candidates(apply_date)
        tag = "强势方向"
    else:
        cands = bt.select_on(apply_date)
        tag = "超卖信号"
        # 前高后首个 B1 跳过（与回测/生产一致）
        if bt.skip_first_b1_after_high:
            cands = [c for c in cands
                     if not _b1_skip(bt.ind_map[c["symbol"]],
                                     bt._date_idx(bt.ind_map[c["symbol"]], apply_date))]

    cands.sort(key=lambda x: -x["score"])
    print(f"候选 {len(cands)} 只（{tag}，配置快照 score_base_mode={snapshot_config(bt)['score_base_mode']}）\n")
    print(f"{'代码':<8}{'名称':<10}{'分数':<8}{'J值':<8}{'收盘':<10}{'距60日高':<10}")
    for c in cands[:15]:
        ind = bt.ind_map[c["symbol"]]
        idx = bt._date_idx(ind, apply_date)
        row = ind.iloc[idx] if idx >= 0 else None
        name = bt.names.get(c["symbol"], "")
        j = f"{row['j']:.1f}" if row is not None else "-"
        px = f"{row['close']:.2f}" if row is not None else "-"
        dd = ""
        if row is not None and idx >= 60:
            hi = ind.iloc[idx - 59:idx + 1]["high"].max()
            dd = f"{(row['close']/hi-1)*100:+.1f}%"
        print(f"{c['symbol']:<8}{name:<10}{c['score']:<8.1f}{j:<8}{px:<10}{dd}")


if __name__ == "__main__":
    main()
