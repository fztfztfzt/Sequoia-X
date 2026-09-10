"""最终策略回测（2026-09-07 定型；配置与 sequoia_x/backtest/presets.apply_final_v7 保持一致）。

选股：自选池 + J<20 + 连续3日缩量(递减且<20日均量) + 深跌过滤(距60日高≥25%)
     + 放量排除(近5日量>20日均量×1.2 无论涨跌) + 强市日(沪深300近20日涨幅≥2%)买强势方向
     + 36f 评分(贴3M低点≤10%视为新底) + 前高后首个B1跳过
买入：分数Top3 + 每日预算=净值60% + 单笔≥净值20%（分数加权分配）
卖出：T+1 / 盈利绿柱放量(保护期2日) / 盈利减半(满仓3天) / 月末盈利清仓(盈利清仓、亏损拿住)
     无止损·无5日不盈利·无移动止盈·无长上影线·无分批止盈

运行：python backtest_simple.py（区间在下方 Backtester 与 load_trade_dates 同步修改）
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


from collections import Counter

from sequoia_x.core.config import get_settings
from sequoia_x.data.engine import DataEngine
from sequoia_x.strategy.zge import ZGeStrategy
from backtest_zge import Backtester, load_trade_dates

INIT_CASH = 1_000_000.0
OUT_JUDGE = "data/backtest_judge.txt"
OUT_DAILY = "data/backtest_daily.txt"


def main() -> None:
    settings = get_settings()
    engine = DataEngine(settings)
    strategy = ZGeStrategy(engine=engine, settings=settings)
    bt = Backtester(
        strategy, "2026-07-06", "2026-09-04",
        signal_window=5, dead_cross_veto=False, min_score=0,
        watchlist=True,
    )
    bt.init_cash = INIT_CASH
    # —— 选股 ——
    bt.j_consec_buy = True
    bt.j_consec_days = 3
    bt.j_consec_vol_ma = 1.0  # 连续递减 且 当日量 < 20日均量
    bt.buy_filter = 3  # 深跌确认：距60日高回撤>=25%才买
    bt.vol_spike_ma = 1.2  # 近5日放量日(>MA20×1.2，无论涨跌)排除
    bt.index_filter = 1  # 沪深300近20日涨幅>=2%判定强市
    bt.index_max_ret = 0.02
    bt.index_strong_buy = True  # 强市日买强势方向
    bt.skip_first_b1_after_high = True  # 前高后首个B1跳过
    # —— 买入仓位（V7 结构）——
    bt.max_positions = 3  # 每次候选取分数前3
    bt.max_total_positions = 0  # 不限总持仓数
    bt.max_daily_buy_ratio = 0.6  # 每日预算 = 净值 × 60%
    bt.min_buy_ratio = 0.20  # 单笔最小仓位 = 净值 × 20%（防碎仓）
    # —— 卖出 ——
    bt.disable_stop_loss = True  # 无止损
    bt.disable_time_stop = True  # 无5日不盈利
    bt.disable_trailing = True  # 无移动止盈
    bt.disable_long_shadow = True  # 无长上影线（曾卖飞002281大牛）
    bt.reduce_half_full_days = 3  # 满仓≥3天，盈利持仓减半
    bt.partial_profit = 0.0  # 分批止盈关（2026-09-07 定档：触发卖出信号直接清仓，回撤更低收益更高）
    bt.partial_sell_fraction = 1 / 3
    bt.monthly_profit_clear = True  # 清仓开
    bt.monthly_clear_day = 0  # 0=每月最后交易日清仓（最优）
    # —— 日志 ——
    bt.judge_out = OUT_JUDGE  # 逐日判断+操作日志
    trade_dates = load_trade_dates("2026-07-06", "2026-09-04")
    bt.market_ok = {d: True for d in trade_dates}
    print(f"自选池 {len(bt.ind_map)} 只，模式：J<20 + 连续3日缩量 + 深跌/放量排除 + 强市强势方向 + 月末清仓\n")

    r = bt.run()

    # 逐日操作文件
    ops_by_date: dict[str, list] = {}
    for op in r["daily_ops"]:
        ops_by_date.setdefault(op["date"], []).append(op)
    nav_map = {n["date"]: n["nav"] for n in r["nav_curve"]}
    lines = []
    for d in trade_dates:
        ops = ops_by_date.get(d, [])
        if ops:
            for op in ops:
                lines.append(
                    f"[{d}] {op['action']} {op['symbol']} {op['shares']}股 "
                    f"@{op['price']:.2f} 金额{op['amount']:.0f} — {op['note']}"
                )
            lines.append(f"[{d}] 当日净值 {nav_map[d]:,.0f}")
            lines.append("")
    with open(OUT_DAILY, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"逐日操作: {OUT_DAILY}（{len(r['daily_ops'])} 笔）  判断日志: {OUT_JUDGE}")

    # 汇总
    nav = r["nav_curve"]
    final = nav[-1]["nav"]
    ret = final / INIT_CASH - 1
    mdd = 0.0
    peak = 0.0
    for n in nav:
        peak = max(peak, n["nav"])
        mdd = min(mdd, (n["nav"] - peak) / peak * 100)
    wins = sum(1 for t in r["trades"] if t["pnl"] > 0)
    reasons = dict(Counter(t["reason"] for t in r["trades"]))
    print("\n=== 汇总 ===")
    print(f"初始资金: {INIT_CASH:,.0f}  期末净值: {final:,.0f}")
    print(f"总收益: {ret*100:+.2f}%  最大回撤: {mdd:.2f}%")
    n_trades = len(r["trades"])
    wr = f"{wins / n_trades * 100:.1f}%" if n_trades else "N/A"
    print(f"交易: {n_trades} 笔，胜率 {wr}")
    print(f"卖出原因分布: {reasons}")
    print(f"期末持仓: {len(r['positions'])} 只")
    print("\n=== 交易明细 ===")
    print(f"{'股票':<8}{'买入日':<12}{'卖出日':<12}{'分数':<6}{'盈亏':<12}{'收益%':<8}{'原因'}")
    for t in sorted(r["trades"], key=lambda x: x["sell_date"]):
        print(f"{t['symbol']:<8}{t['buy_date']:<12}{t['sell_date']:<12}{t['score']:<6.0f}{t['pnl']:>+10.0f}{t['ret']*100:>+7.1f}%  {t['reason']}")

    # 月度收益：按月取月末净值，计算月收益率与累计净值
    print("\n=== 月度盈亏 ===")
    monthly: dict[str, float] = {}
    for n in nav:
        monthly[n["date"][:7]] = n["nav"]  # 同月后值覆盖 = 月末净值
    prev_nav = INIT_CASH
    for m in sorted(monthly):
        nav_m = monthly[m]
        ret_m = (nav_m / prev_nav - 1) * 100
        cum = (nav_m / INIT_CASH - 1) * 100
        print(f"{m}  月末净值 {nav_m:>12,.0f}  月收益 {ret_m:+6.2f}%  累计 {cum:+7.2f}%")
        prev_nav = nav_m


if __name__ == "__main__":
    main()
