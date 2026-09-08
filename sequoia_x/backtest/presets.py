"""策略回测配置预设：各策略/变体的统一入口，保证实验可追溯。

用法：
    from sequoia_x.backtest.presets import make_final_v7, apply_variant
    bt = make_final_v7("2026-07-06", "2026-09-04")
    apply_variant(bt, buy_filter_dd_win=90)  # 做消融时覆盖单一参数
"""

from sequoia_x.backtest.datasource import load_trade_dates
from sequoia_x.core.config import get_settings
from sequoia_x.data.engine import DataEngine
from sequoia_x.strategy.zge import ZGeStrategy

INIT_CASH = 1_000_000.0


def apply_final_v7(bt, score_base_mode: str = "36f") -> None:
    """ZGe V7 定档配置（2026-09-07）：36f 评分 + 无分批止盈 + 全部过滤规则。

    选股：J<20 + 连续3日缩量(递减且<20日均量) + 深跌过滤(距60日高≥25%)
         + 放量排除(近5日>20日均量×1.2) + 强市日(沪深300近20日涨幅≥2%)买强势方向
         + 前高后首个 B1 跳过
    买入：分数 Top3 + 每日预算=净值60% + 单笔≥净值20%（分数加权分配）
    卖出：T+1 / 盈利绿柱放量 / 盈利减半(满仓3天) / 月末盈利清仓（亏损拿住）
         无止损·无5日不盈利·无移动止盈·无长上影线·无分批止盈
    """
    import backtest_zge

    backtest_zge.SCORE_BASE_MODE = score_base_mode
    bt.init_cash = INIT_CASH
    # 选股
    bt.j_consec_buy = True
    bt.j_consec_days = 3
    bt.j_consec_vol_ma = 1.0
    bt.buy_filter = 3
    bt.buy_filter_dd = 0.25
    bt.buy_filter_dd_win = 60
    bt.buy_filter_dd_peak = 0
    bt.vol_spike_ma = 1.2
    bt.index_filter = 1
    bt.index_max_ret = 0.02
    bt.index_strong_buy = True
    bt.strong_j_max = 0  # 强市分支不设 J 上限（消融验证：J≤50 使 2 年收益 +214%→+12%）
    bt.strong_ret20_max = 0  # 强市分支不设涨幅上限（消融验证：ret20≤40% 使 2 年收益 +214%→+74%）
    bt.skip_first_b1_after_high = True
    # 仓位
    bt.max_positions = 3
    bt.max_total_positions = 0
    bt.max_daily_buy_ratio = 0.6
    bt.min_buy_ratio = 0.20
    # 卖出
    bt.disable_stop_loss = True
    bt.disable_time_stop = True
    bt.disable_trailing = True
    bt.disable_long_shadow = True
    bt.partial_profit = 0.0
    bt.partial_sell_fraction = 1 / 3
    bt.reduce_half_full_days = 3
    bt.monthly_profit_clear = True
    bt.monthly_clear_day = 0


def make_final_v7(start: str, end: str, score_base_mode: str = "36f"):
    """构建一只已应用定档配置的 Backtester（行情过滤与日志按需关闭）。"""
    settings = get_settings()
    engine = DataEngine(settings)
    strategy = ZGeStrategy(engine=engine, settings=settings)
    bt = _new_backtester(strategy, start, end)
    apply_final_v7(bt, score_base_mode=score_base_mode)
    return bt


def apply_variant(bt, **overrides) -> None:
    """在已有配置上覆盖任意参数（消融实验用）。"""
    for k, v in overrides.items():
        setattr(bt, k, v)


def _new_backtester(strategy, start: str, end: str):
    from backtest_zge import Backtester

    bt = Backtester(
        strategy, start, end,
        signal_window=5, dead_cross_veto=False, min_score=0,
        watchlist=True,
    )
    bt.judge_out = None
    bt.market_ok = {d: True for d in load_trade_dates(start, end)}
    return bt
