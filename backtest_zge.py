"""ZGe 策略回测引擎（策略专属实现；通用数据/指标/记录在 sequoia_x/backtest/）。

当前引擎支持的开关极多（评分模式/买卖规则/仓位控制/消融开关全部参数化），
实际跑哪套配置由调用方决定：
- 定档配置（2026-09-07）：sequoia_x/backtest/presets.apply_final_v7()
  = 36f 评分 + 无分批止盈 + 深跌60日/25% + 连续3日缩量 + 放量1.2排除 + 强市强势方向
- backtest_simple.py 为定档配置的独立运行脚本

引擎内保留的历史规则（止损/移动止盈/5日不盈利/长上影线/分批）在定档配置中
全部关闭（disable_*/partial_profit=0），仅为消融实验保留。
每次 run() 自动记录结果到 data/backtest_records.md + .jsonl 台账。
"""

import argparse
import json
import time
from datetime import date, timedelta

import pandas as pd

from sequoia_x.backtest import (  # 通用框架：数据层 / 指标 / 记录
    DB_PATH,
    _bs_retry_fetch,
    _disk_cache,
    _disk_cache_save,
    load_index_ma,
    load_trade_dates,
    record_backtest,
    summarize,
)
from sequoia_x.backtest.datasource import CACHE_DIR  # noqa: F401  兼容旧引用
from sequoia_x.core.config import get_settings
from sequoia_x.data.engine import DataEngine
from sequoia_x.strategy.zge import ZGeStrategy

INIT_CASH = 100_000.0
STOP_LOSS = 0.05         # 止损 5%（当日 low 击穿即触发，次日开盘卖出）
VOL_SELL_RATIO = 2 / 3   # 量能阈值：当日量 > 前日量 × 2/3（盈利中绿柱卖出）
MAX_HOLD_DAYS = 5        # 5 天不盈利卖出
MIN_HOLD_FOR_VOL = 2     # 量能卖出保护期：买入后前 2 个交易日不触发（第 3 个交易日可触发）
TRAIL_PROFIT = 0.08      # 移动止盈触发线：盈利 ≥8%
TRAIL_BACK = 0.03        # 移动止盈回撤：从峰值收盘回撤 3% 止盈
STOP_VOL_MA = 1.0        # 止损需放量：当日量 < 20日均量 × 此值时大跌不止损（缩量下跌视为洗盘）
SCORE_BASE_MODE = "36f"  # 超卖分数基准窗口：36=min(3M,6M)，3=仅3M，6=仅6M，36f=贴3M低点时忽略老6M底（2026-09-07 定型）
SCORE_FRESH_PCT = 10.0   # 36f 模式：当前价距 3M 低点 ≤ 此百分比(%) 视为「回落后的新底」，基准改用 3M 低点
LONG_SHADOW_BODY_RATIO = 2.0  # 长上影线：上影线 ≥ 实体 × 此值（盈利中红柱滞涨卖出）
FEE_RATE = 0.0           # 手续费（默认 0，可调）


def load_breadth(ind_map: dict[str, pd.DataFrame]) -> dict[str, float]:
    """市场宽度：每个交易日全市场收盘上涨股票占比 {date: ratio}（0~1）。"""
    parts = []
    for sym, ind in ind_map.items():
        t = ind[["date", "close"]].copy()
        t["up"] = t["close"] > t["close"].shift(1)
        parts.append(t.dropna(subset=["close", "up"]))
    if not parts:
        return {}
    all_df = pd.concat(parts)
    grp = all_df.groupby("date")["up"].agg(["sum", "count"])
    return {d: s / c for d, s, c in zip(grp.index, grp["sum"], grp["count"])}


class Backtester:
    def __init__(
        self, strategy: ZGeStrategy, start: str, end: str,
        vol_ratio: float = 2 / 3, signal_window: int = 5,
        dead_cross_veto: bool = True, resonance_window: int = 5,
        min_score: int = 60, watchlist: bool = True,
        deep_bonus: int = 0, require_n_shape: bool = True,
    ) -> None:
        self.strategy = strategy
        self.start, self.end = start, end
        self.vol_ratio = vol_ratio  # 量能卖出阈值：当日量 > 前日量 × vol_ratio
        self.signal_window = signal_window  # B1 信号窗口（交易日）
        self.dead_cross_veto = dead_cross_veto  # MACD 死叉当日是否一票否决
        self.resonance_window = resonance_window  # 共振检测窗口（交易日）
        self.min_score = min_score  # 质量分入选门槛
        self.deep_bonus = deep_bonus  # 深度超卖（J≤0）额外加分
        self.require_n_shape = require_n_shape  # B1 是否要求 N 型（False=仅 J超卖+缩量）
        self.simple_signal = False  # 极简模式：仅 J超卖+缩量 选股，忽略择时/死叉/共振/质量分
        self.j_consec_buy = False  # J<20 + 连续N天缩量 模式（用户指定，其他不看）
        self.j_consec_days = 3  # 连续缩量天数
        self.j_consec_loose = 0  # 0=严格连续递减；>0=近 N 日中至少 j_consec_days 日缩量（不要求连续）
        self.j_consec_vol_ma = 0.0  # 0=仅量递减；>0 时要求当日量 < 20日均量 × 此系数
        self.vol_spike_ma = 0.0  # 放量排除：近 5 日量 > 20日均量 × 此值则不选（0=关）
        self.vol_spike_chg = 0.03  # 兼容旧配置，当前放量排除不区分涨跌
        self.stop_vol_ma = STOP_VOL_MA  # 止损量能门槛：当日量 ≥ 20日均量×此值才止损（0=无条件止损）
        self.disable_stop_loss = False  # True=完全关闭止损规则
        self.stop_loss_pct = STOP_LOSS  # 止损幅度（当日 low 击穿买入价×(1-此值) 触发，次日开盘卖出）
        self.disable_time_stop = False  # True=关闭 5 日不盈利规则
        self.disable_trailing = False  # True=关闭移动止盈规则
        self.disable_long_shadow = False  # True=关闭长上影线红柱卖出规则
        self.init_cash: float = INIT_CASH  # 初始资金
        self.max_positions: int = 0  # 每次买入最多股票数（0=不限，按分数排序取前 N）
        self.max_total_positions: int = 0  # 同时持仓最多股票数（0=不限；>0 时买入按剩余空位裁剪）
        self.weak_max_total_positions: int = 0  # 弱市持仓上限（0=与强市同；强市/弱市动态切换用）
        self.weak_from_date: str | None = None  # 强制切弱市日期：此日期起忽略 strong_day 直接弱市模式
        self.max_daily_buy_ratio = 0.0  # 每日买入上限：当日净值 × 此比例（0=不限）
        self.max_daily_buy_ratio_weak = 0.0  # 弱市（大盘不强）每日买入上限：当日净值 × 此比例（0=与强市同）
        self.min_buy_ratio = 0.0  # 单笔最小仓位：买入金额 < 当日净值 × 此值则不买（0=关，防碎仓堆积）
        self.weak_min_buy_ratio = 0.0  # 弱市单笔最小仓位（0=与强市同）
        self.buy_filter = 0  # 左侧买入过滤：1=前3日内现新低不买；2=收盘<MA5且前3日现新低不买；3=距60日高回撤<buy_filter_dd不买（0=关）
        self.buy_filter_dd = 0.25  # buy_filter=3 的深跌阈值：距高点回撤 ≥ 此值才允许买入
        self.buy_filter_dd_win = 60  # 深跌回撤窗口（交易日）：下跌途中横盘的票 60 日会截掉真正高点，可放宽到 90/120
        self.buy_filter_dd_peak = 0  # 0=窗口最高价；>0=窗口内最近的摆动高点（±N 日内最高视为峰值）
        self.buy_filter_dd_peak_j50 = False  # 峰值法附加：峰值后 J 须曾回升 ≥50（排除峰值后第一个 B1）
        self.sector_filter = False  # 板块强度过滤：只买强势行业（板块近 sector_win 日平均涨幅 ≥ sector_threshold）的票
        self.sector_win = 20  # 板块强度窗口（交易日）
        self.sector_threshold = 0.0  # 板块强度阈值（平均涨幅）
        self.index_filter = 0  # 大盘强势过滤：1=沪深300近20日涨幅≥index_max_ret时禁止买入/加仓（强势市超卖反转失效）
        self.index_max_ret = 0.02  # 大盘强势阈值（20日涨幅）
        self.index_ret5_filter = False  # 强市转弱快速信号：20日涨幅达标但近5日≤0时视为已转弱（提前切弱市模式）
        self.clear_strong_on_weak = False  # 强转弱清仓：非强市日清掉强市模式买入的持仓
        self.monthly_profit_clear = False  # 月末盈利清仓：每月最后交易日盈利持仓清仓、亏损拿住
        self.monthly_clear_day = 0  # 清仓日：0=每月最后交易日；>0=每月该自然日（含）后第一个交易日
        self.hold_through_holiday = False  # 长假顺延清仓：月末清仓日与下一交易日间隔 > holiday_gap_days 时顺延到节后第一个交易日
        self.holiday_gap_days = 6  # 长假判定：间隔 >6 自然日才算长假（国庆/春节；五一 6 天、元旦 5 天不顺延）
        self.holiday_clear_allow_buy = False  # 顺延后的清仓日是否允许当天买入（A股卖出资金当日可用）
        self.holiday_clear_dates: set[str] = set()  # 顺延后的清仓日（内部状态）
        self.index_strong_buy = False  # 大盘强势时不空仓，改买强势方向（板块强度≥中位且近20日上涨）
        self.strong_j_max = 50.0  # 强势方向买入的 J 上限：J 超过此值（高位过热）不买（0=关；选股于 _strong_candidates 接入）
        self.strong_ret20_max = 0.0  # 强势方向近20日涨幅上限（0=关）：防止情绪顶点追高（300014 案例）
        # 成交口径："close"=T日信号T日收盘价成交（回测口径）；"open_next"=T日信号T+1日开盘价成交（实盘口径，
        #   含隔夜跳空；open_gap_max>0 时开盘高于信号收盘×(1+gap) 则放弃买入——追高保护）
        self.exec_price = "close"
        self.open_gap_max = 0.0
        self.partial_profit = 0.0  # 分批止盈阈值：盈利 ≥ 此值后绿柱放量/长上影只卖 partial_sell_fraction（0=关）
        self.partial_sell_fraction = 1 / 3  # 分批止盈卖出比例
        self._hs300: dict[str, float] = {}  # 沪深300 日线收盘
        self._hs300_dates: list[str] = []
        self.industry_map: dict[str, str] = {}  # symbol -> 行业
        self._sector_cache: dict[tuple, float | None] = {}  # (行业, 日期) -> 板块强度
        self._sector_median_cache: dict[str, float | None] = {}  # 日期 -> 当日板块强度中位数
        self.full_pos_ratio = 0.95  # 满仓判定：持仓市值 / 净值 ≥ 此值
        self.reduce_half_full_days = 0  # 满仓连续 N 天后各票卖一半（0=关闭）
        self._full_days = 0  # 连续满仓天数（内部状态）
        self.skip_first_b1_after_high = False  # 前高后首个 B1 跳过，J 回 50+ 后再现 B1 才买
        self.high_window = 60  # 前高定义：N 个交易日内高点（60≈3个月）
        self.warmup_days = 90  # 预热期（交易日）：回测起点前先跑状态机，避免首日一刀切
        self._b1_state: dict[str, dict] = {}  # 每只票的 B1 状态机
        self.dead_cross_deep_exempt = False  # 死叉豁免：死叉但 J≤0 时不否决（深超卖极端信号）
        self.watchlist = strategy._load_watchlist() if watchlist else set()
        if self.watchlist:
            from sequoia_x.core.logger import get_logger as _glog
            _glog(__name__).info(f"回测候选池限定为自选股：{len(self.watchlist)} 只")
        self.market_ok = load_index_ma(start, end, 20)  # 行情过滤：沪深300 close > MA20
        # 预计算指标表（限定自选池，速度快且与生产口径一致）
        all_syms = strategy.engine.get_local_symbols()
        self.symbols = [s for s in all_syms if not self.watchlist or s in self.watchlist]
        self.ind_map: dict[str, pd.DataFrame] = {}
        for sym in self.symbols:
            try:
                df = strategy.engine.get_ohlcv(sym)
                if len(df) < strategy._MIN_BARS:
                    continue
                if strategy._has_data_gap(df):
                    continue
                self.ind_map[sym] = strategy._indicators(df)
            except Exception:
                continue
        # 名称与行业缓存（回测期不变）
        from sequoia_x.notify.stock_names import get_stock_names
        self.names = get_stock_names(list(self.ind_map))
        # 行业映射统一读 data/industry_map.json（与生产 zge_v7 同源，refresh_industry_map.py 刷新）；
        # 文件缺失时才回退 baostock 实时拉取并写磁盘缓存
        import hashlib
        try:
            with open("data/industry_map.json", encoding="utf-8") as _f:
                full_map = json.load(_f)
            self.industries = {s: full_map.get(s, "") for s in self.ind_map}
        except FileNotFoundError:
            ind_key = "industries_" + hashlib.md5(",".join(sorted(self.ind_map)).encode()).hexdigest()[:12]
            cached_ind = _disk_cache(ind_key)
            if cached_ind is not None:
                self.industries = cached_ind
            else:
                self.industries = {}
                for _ in range(5):
                    self.industries = strategy._get_industries(list(self.ind_map))
                    if any(self.industries.values()):
                        break
                    time.sleep(2)
                _disk_cache_save(ind_key, self.industries)
        self.factor_cache: dict[str, float] = {}  # symbol -> 复权价/实际价（查询结果另存磁盘缓存）
        # 节后冷却期：no_buy_dates 集合内的交易日禁止买入（如国庆：9月末清仓后至 10-12 空仓观望）
        self.no_buy_dates: set[str] = set()
        self.record_label = "ZGe实验"  # 回测台账中的名称（run() 自动记录）
        self.record_notes = ""  # 回测台账备注
        self._pending_orders: list[dict] = []  # exec_price="open_next" 时 T 日挂单，T+1 开盘执行
        self.market_cap: dict[str, float] = {}
        try:
            with open("data/market_cap.json", encoding="utf-8") as f:
                self.market_cap = json.load(f)
        except FileNotFoundError:
            pass  # 缺市值文件时同分候选按原顺序

    def _hs300_ret20(self, d: str) -> float | None:
        """沪深300 近 20 交易日涨幅（懒加载日线，含回测区间前 45 天，带重试+磁盘缓存）。"""
        if not self._hs300:
            import baostock as bs
            from datetime import timedelta

            cache_key = f"hs300_{self.start}_{self.end}"
            cached = _disk_cache(cache_key)
            if cached is not None:
                self._hs300 = {k: v for k, v in cached.items()}
            else:
                pre = (date.fromisoformat(self.start) - timedelta(days=60)).strftime("%Y-%m-%d")

                def _fetch() -> list:
                    lg = bs.login()
                    if lg.error_code != "0":
                        raise RuntimeError(f"baostock 登录失败: {lg.error_msg}")
                    try:
                        rs = bs.query_history_k_data_plus(
                            "sh.000300", "date,close", start_date=pre, end_date=self.end, frequency="d")
                        rows = []
                        while rs.next():
                            r = rs.get_row_data()
                            if r[1]:
                                rows.append((r[0], float(r[1])))
                        return rows
                    finally:
                        bs.logout()

                rows = _bs_retry_fetch(_fetch, min_rows=30)
                self._hs300 = dict(rows)
                _disk_cache_save(cache_key, self._hs300)
            self._hs300_dates = sorted(self._hs300)
        if d not in self._hs300:
            return None
        i = self._hs300_dates.index(d)
        if i < 20:
            return None
        return self._hs300[self._hs300_dates[i]] / self._hs300[self._hs300_dates[i - 20]] - 1

    def _hs300_ret5(self, d: str) -> float | None:
        """沪深300 近 5 交易日涨幅（强市转弱快速信号：5 日转跌立即切换弱市模式）。"""
        if not self._hs300:
            self._hs300_ret20(d)  # 触发懒加载
        if d not in self._hs300:
            return None
        i = self._hs300_dates.index(d)
        if i < 5:
            return None
        return self._hs300[self._hs300_dates[i]] / self._hs300[self._hs300_dates[i - 5]] - 1

    def _strong_candidates(self, d: str) -> list[dict]:
        """大盘强势日的强势方向候选：板块强度≥当日中位 + 近20日上涨 + 当日量≥5日均量，按20日涨幅降序取前N。"""
        median = self._sector_median(d)
        out = []
        for sym, ind in self.ind_map.items():
            i = self._date_idx(ind, d)
            if i < 20:
                continue
            industry = self.industries.get(sym, "")
            if industry and median is not None:
                if self._sector_strength(industry, d) < median:
                    continue
            row = ind.iloc[i]
            if "ST" in self.names.get(sym, "").upper():
                continue  # ST 过滤（与生产 zge_v7 口径一致）
            # 强势方向不接大阴线：当日高开低走（跌幅超过 -2%）说明追高被砸，跳过
            #   （600396 8/14 前日+11.5% 暴涨后 -6.5% 大阴 = 顶部形态；002281 4/22 阳线趋势中可买）
            if row["close"] / row["open"] - 1 < -0.02:
                continue
            ret20 = row["close"] / ind.iloc[i - 20]["close"] - 1
            if ret20 <= 0:
                continue  # 只买近 20 日上涨的
            # 强势方向追高保护（消融开关，0=关）：
            #   strong_ret20_max：近 20 日涨幅超过此值不追（300014 2024-10-08 ret20>+80% 追在情绪顶点，
            #   浮亏 -32.7% 拿 335 天的反面案例）
            if self.strong_ret20_max > 0 and ret20 > self.strong_ret20_max:
                continue
            #   strong_j_max：J 超过此值（高位过热）不买（参数已存在，此前未接入选股）
            if self.strong_j_max > 0 and row["j"] > self.strong_j_max:
                continue
            vol5 = ind.iloc[i - 4:i + 1]["volume"].mean()
            if row["volume"] < vol5:
                continue  # 当日量 ≥ 5日均量（活跃/放量）
            score = max(10.0, min(100.0, ret20 * 200))  # 20日涨10%→20分，涨50%→100分
            out.append({"symbol": sym, "price": row["close"], "score": score})
        out.sort(key=lambda x: (-x["score"], self.market_cap.get(x["symbol"], 0)))
        return out[: self.max_positions]

    def _sector_strength(self, industry: str, d: str) -> float | None:
        """板块近 sector_win 日平均涨幅（自选池同行业成分股复权涨幅均值），按(行业,日期)缓存。"""
        key = (industry, d)
        if key in self._sector_cache:
            return self._sector_cache[key]
        rets = []
        for sym, ind_ in self.ind_map.items():
            if self.industries.get(sym) != industry:
                continue
            i = self._date_idx(ind_, d)
            if i < self.sector_win:
                continue
            rets.append(ind_.iloc[i]["close"] / ind_.iloc[i - self.sector_win]["close"] - 1)
        v = sum(rets) / len(rets) if rets else None
        self._sector_cache[key] = v
        return v

    def _sector_median(self, d: str) -> float | None:
        """当日全部板块强度的中位数（板块过滤基准：只买跑赢中位板块的票）。"""
        if d in self._sector_median_cache:
            return self._sector_median_cache[d]
        vals = []
        for industry in {self.industries.get(s, "") for s in self.ind_map}:
            if not industry:
                continue
            v = self._sector_strength(industry, d)
            if v is not None:
                vals.append(v)
        m = sorted(vals)[len(vals) // 2] if vals else None
        self._sector_median_cache[d] = m
        return m

    def _real_factor(self, sym: str) -> float:
        """复权因子 = 复权收盘 / 实际收盘（最新一日），用于股数/金额换算。

        指标判断用复权价（比例正确），资金/股数用实际价。
        带重试+磁盘缓存（key 含最新日期）；失败抛异常而非静默返回 1.0，
        否则随机几只股数错一个量级，回测结果不可信。
        """
        if sym in self.factor_cache:
            return self.factor_cache[sym]
        import baostock as bs

        ind = self.ind_map[sym]
        # 因子按回测窗口末日计算：若用数据末行，窗口后同步的新 K 线会改变因子，
        # 经整手取整/最低仓位阈值级联放大，导致窗口内回测结果随窗口外数据漂移
        dates = ind["date"]
        mask = dates <= self.end
        last_date = dates[mask].iloc[-1] if mask.any() else dates.iloc[-1]
        adj_close = float(ind.loc[dates == last_date, "close"].iloc[0])
        cache_key = f"factor_{sym}_{last_date}"
        cached = _disk_cache(cache_key)
        if cached is not None:
            self.factor_cache[sym] = cached["factor"]
            return cached["factor"]

        code = ("sh." if sym.startswith(("6", "9")) else "sz.") + sym
        pre = (date.fromisoformat(last_date) - timedelta(days=15)).strftime("%Y-%m-%d")

        def _fetch() -> list:
            lg = bs.login()
            if lg.error_code != "0":
                raise RuntimeError(f"baostock 登录失败: {lg.error_msg}")
            try:
                rs = bs.query_history_k_data_plus(
                    code, "date,close", start_date=pre, end_date=last_date,
                    frequency="d", adjustflag="3",
                )
                rows = []
                while rs.next():
                    row = rs.get_row_data()
                    if row[1]:
                        rows.append((row[0], float(row[1])))
                return rows
            finally:
                bs.logout()

        rows = _bs_retry_fetch(_fetch, min_rows=2)
        real = rows[-1][1]
        if rows[-1][0] != last_date:
            raise RuntimeError(f"[{sym}] 复权因子最后日期 {rows[-1][0]} != {last_date}")
        if real <= 0:
            raise RuntimeError(f"[{sym}] 复权因子实际收盘异常: {real}")
        factor = adj_close / real
        self.factor_cache[sym] = factor
        _disk_cache_save(cache_key, {"factor": factor})
        return factor

    def _shrink_ok(self, vs: pd.Series, idx: int) -> bool:
        """缩量判定：严格模式=连续 j_consec_days 日递减；宽松模式=近 j_consec_loose 日中至少 j_consec_days 日递减。"""
        days = self.j_consec_days
        if self.j_consec_loose:
            need = self.j_consec_loose
            if idx < need:
                return False
            shrink = sum(1 for k in range(1, need + 1) if vs.iloc[idx - k] < vs.iloc[idx - k - 1])
            return shrink >= days
        if idx < days:
            return False
        return all(vs.iloc[idx - k] < vs.iloc[idx - k - 1] for k in range(days))

    @staticmethod
    def _recent_peak_high(ind: pd.DataFrame, idx: int, win: int, order: int) -> tuple[float, int]:
        """窗口内最近的摆动高点：从当前往前找第一个「±order 日内最高」的 bar（当前下跌段的起点）。

        返回 (峰值价, 峰值下标)；找不到摆动高点时回退窗口最高价。
        """
        hi = ind["high"].reset_index(drop=True)
        lo = max(0, idx - win + 1)
        for i in range(idx - order, lo - 1, -1):
            seg = hi.iloc[max(0, i - order): i + order + 1]
            if hi.iloc[i] >= seg.max():
                return float(hi.iloc[i]), i
        imax = int(hi.iloc[lo: idx + 1].idxmax())
        return float(hi.iloc[imax]), imax

    def _passes_buy_filters(self, sym: str, ind: pd.DataFrame, idx: int, d: str, strong_day: bool) -> bool:
        if strong_day:
            return True
        row = ind.iloc[idx]
        if self.buy_filter:
            if self.buy_filter == 1 or self.buy_filter == 2:
                recent_low = False
                for j in range(idx - 3, idx):
                    if j < 5:
                        break
                    if ind.iloc[j]["low"] <= ind.iloc[j - 5:j]["low"].min():
                        recent_low = True
                        break
                if self.buy_filter == 1 and recent_low:
                    return False
                if self.buy_filter == 2 and recent_low and idx >= 4:
                    ma5 = ind.iloc[idx - 4:idx + 1]["close"].mean()
                    if row["close"] < ma5:
                        return False
            elif self.buy_filter == 3 and idx >= self.buy_filter_dd_win:
                w = self.buy_filter_dd_win
                if self.buy_filter_dd_peak:
                    hi_win, peak_i = self._recent_peak_high(ind, idx, w, self.buy_filter_dd_peak)
                    if self.buy_filter_dd_peak_j50:
                        jv = ind["j"].iloc[peak_i: idx + 1].to_numpy()
                        below = jv < 20
                        ok = False
                        if below.any():
                            first_low = int(below.argmax())
                            ok = bool((jv[first_low:] >= 50).any())
                        if not ok:
                            return False
                else:
                    hi_win = ind.iloc[idx - w + 1:idx + 1]["high"].max()
                if row["close"] >= hi_win * (1 - self.buy_filter_dd):
                    return False
        if self.sector_filter:
            industry = self.industries.get(sym, "")
            if industry:
                strength = self._sector_strength(industry, d)
                median = self._sector_median(d)
                if strength is None or median is None or strength < median:
                    return False
        return True

    def _date_idx(self, ind: pd.DataFrame, d: str) -> int:
        try:
            return ind.index[ind["date"] == d][0]
        except IndexError:
            return -1

    def _resonance_score(self, df: pd.DataFrame) -> int:
        """近 resonance_window 日内命中其他策略信号的共振加分（上限 60）。

        与 ZGeStrategy._resonance_score 同逻辑，窗口可配置（放宽用）。
        """
        score = 0
        n = len(df)
        start = max(0, n - 1 - self.resonance_window)
        seg = df.iloc[start:]
        close, high, low, opn, vol, amt = seg["close"], seg["high"], seg["low"], seg["open"], seg["volume"], seg["turnover"]

        for i in range(len(seg)):
            pos = start + i
            if pos >= 20 and close.iloc[i] > df["high"].iloc[pos - 20:pos].max() and amt.iloc[i] > 1e8:
                score += 20
                break

        for i in range(len(seg)):
            pos = start + i
            if pos >= 120 and close.iloc[i] >= df["close"].iloc[pos - 119:pos].quantile(0.90):
                score += 20
                break

        for i in range(len(seg)):
            pos = start + i
            if pos >= 40:
                w40 = df.iloc[max(0, pos - 39):pos + 1]
                if (
                    len(w40) >= 10
                    and w40["high"].max() / w40["low"].min() > 1.6
                    and w40["high"].tail(10).max() / w40["low"].tail(10).min() < 1.15
                ):
                    score += 15
                    break

        ma5 = df["close"].rolling(5).mean()
        ma20 = df["close"].rolling(20).mean()
        v20 = df["volume"].rolling(20).mean()
        for i in range(len(seg)):
            pos = start + i
            if (
                pos >= 2
                and ma5.iloc[pos - 1] < ma20.iloc[pos - 1]
                and ma5.iloc[pos] > ma20.iloc[pos]
                and vol.iloc[i] > v20.iloc[pos] * 1.5
            ):
                score += 15
                break

        for i in range(len(seg)):
            pos = start + i
            if pos >= 2:
                p2, p1, d = df.iloc[pos - 2], df.iloc[pos - 1], df.iloc[pos]
                if (
                    p1["close"] >= p2["close"] * 1.095
                    and d["close"] < d["open"]
                    and d["volume"] > p1["volume"] * 2.0
                ):
                    score += 10
                    break

        return min(score, 60)

    def select_on(self, d: str) -> list[dict]:
        """返回当日质量分达标且通过全部过滤的候选 [{symbol, score, price, sector}]。"""
        cands = []
        for sym, ind in self.ind_map.items():
            idx = self._date_idx(ind, d)
            if idx < 0:
                continue  # 当日停牌/无数据，跳过
            last = ind.iloc[idx]
            if self.j_consec_buy:
                # J<20 + 缩量（严格=连续 N 天递减；宽松=近 N 日中至少 days 日递减）
                if not (last["j"] < 20):
                    continue
                vs = ind["volume"]
                if not self._shrink_ok(vs, idx):
                    continue
                if self.j_consec_vol_ma > 0:
                    vma = ind["vol_ma20"].iloc[idx]
                    if not (vs.iloc[idx] < vma * self.j_consec_vol_ma):
                        continue
                # 放量排除：近 5 日内（不含当日）出现量 > 20日均量×vol_spike_ma 的放量日（无论涨跌）则不选
                #   （放量会抬高 MA20 基准制造假缩量；放量阴线=出货形态，比放量大涨更危险，
                #     002466 8/28 放量 1.82x 长上影阴线后 9/3 缩量 4 天被误选是反面案例；
                #     000657 8/27 放量+大涨被挡是原始场景）
                if self.vol_spike_ma > 0 and idx >= 5:
                    vma5 = ind["vol_ma20"].iloc[idx]
                    if vs.iloc[idx - 5:idx].max() > vma5 * self.vol_spike_ma:
                        continue
                if "ST" in self.names.get(sym, "").upper():
                    continue
                # 分数：当前价距最近 3M/6M 最低收盘价的涨幅，越接近最低价分越高
                #   base = min(3M最低, 6M最低)；涨幅 pct=(close/base-1)*100
                #   score = max(0, 100 - pct*2)：贴底→100分，涨25%→50分，涨≥50%→0分
                c = last["close"]
                low3 = ind["close"].iloc[max(0, idx - 59): idx + 1].min()
                low6 = ind["close"].iloc[max(0, idx - 119): idx + 1].min()
                if SCORE_BASE_MODE == "3":
                    base = low3
                elif SCORE_BASE_MODE == "6":
                    base = low6
                elif SCORE_BASE_MODE == "36f":
                    # 底→高→回落形态区分：贴着 3M 低点时是新底，忽略半年前的老底
                    pct3 = (c / low3 - 1) * 100 if low3 > 0 else 100
                    base = low3 if pct3 <= SCORE_FRESH_PCT else min(low3, low6)
                else:
                    base = min(low3, low6)
                pct = (c / base - 1) * 100 if base > 0 else 100
                score = max(0, 100 - pct * 2)
                cands.append(
                    {"symbol": sym, "score": score, "price": c,
                     "sector": self.industries.get(sym, "")}
                )
                continue
            if not last["trend_up"]:
                continue
            if self.dead_cross_veto and last["macd_dead_cross"]:
                if not (self.dead_cross_deep_exempt and last["j"] <= 0):
                    continue  # 死叉否决（豁免深超卖 J≤0 的极端信号）
            tail = ind.iloc[max(0, idx - self.signal_window + 1): idx + 1]
            if self.simple_signal:
                # 极简模式：只看 J 超卖 + 缩量，忽略 N 型/择时/死叉/共振/质量分
                if not (tail["j_oversold"].any() and tail["vol_shrink"].any()):
                    continue
                if "ST" in self.names.get(sym, "").upper():
                    continue
                # 简化分：深度（J 越低越高）+ 新鲜度（超卖越近越高），仅用于资金占比
                j_dates = tail.index[tail["j_oversold"]]
                j_age = tail.index[-1] - j_dates[-1]
                depth = max(0, 40 - min(last["j"], 40))
                fresh = 20 if j_age == 0 else (10 if j_age == 1 else 5)
                score = depth + fresh
                cands.append(
                    {"symbol": sym, "score": score, "price": last["close"],
                     "sector": self.industries.get(sym, "")}
                )
                continue
            if self.require_n_shape:
                if not (tail["j_oversold"].any() and tail["vol_shrink"].any() and tail["n_shape"].any()):
                    continue
            else:
                # 仅 J 超卖 + 缩量（去掉 N 型约束）
                if not (tail["j_oversold"].any() and tail["vol_shrink"].any()):
                    continue
            if "ST" in self.names.get(sym, "").upper():
                continue
            # 深回调否决
            hi10 = ind["high"].iloc[max(0, idx - 9): idx + 1].max()
            drawdown = (hi10 - last["close"]) / hi10 * 100
            if drawdown > self.strategy._MAX_DRAWDOWN:
                continue
            base = self.strategy._base_score(ind.iloc[: idx + 1])
            res = self._resonance_score(ind.iloc[: idx + 1])
            total = base + res
            if self.deep_bonus and last["j"] <= 0:
                total += self.deep_bonus  # 深度超卖（J≤0）信号质量加成
            if total < self.min_score:
                continue
            cands.append(
                {"symbol": sym, "score": total, "price": last["close"],
                 "sector": self.industries.get(sym, "")}
            )
        # 板块去重：按分数降序、同分按市值升序（低市值优先），同板块最多 3 只
        cands.sort(key=lambda c: (-c["score"], self.market_cap.get(c["symbol"], 0)))
        sector_cnt: dict[str, int] = {}
        dedup = []
        for c in cands:
            s = c["sector"]
            if s and sector_cnt.get(s, 0) >= self.strategy._SECTOR_CAP:
                continue
            sector_cnt[s] = sector_cnt.get(s, 0) + 1
            dedup.append(c)
        return dedup

    def _judge_lines_for(self, d: str, cands: list[dict]) -> list[str]:
        """生成当日信号判断行（候选 + J/量比明细）。"""
        lines = []
        for c in cands:
            sym = c["symbol"]
            ind = self.ind_map[sym]
            idx = self._date_idx(ind, d)
            if idx < 3:
                continue
            row = ind.iloc[idx]
            vs = ind["volume"]
            v20r = vs.iloc[idx] / ind["vol_ma20"].iloc[idx] if ind["vol_ma20"].iloc[idx] else 0
            r1 = vs.iloc[idx] / vs.iloc[idx - 1] if vs.iloc[idx - 1] else 0
            r2 = vs.iloc[idx - 1] / vs.iloc[idx - 2] if vs.iloc[idx - 2] else 0
            r3 = vs.iloc[idx - 2] / vs.iloc[idx - 3] if vs.iloc[idx - 3] else 0
            lines.append(
                f"[{d}] [信号] {sym} {self.names.get(sym, '')}: J={row['j']:.1f} "
                f"量比3日={r3:.2f}→{r2:.2f}→{r1:.2f} 量/20均={v20r:.2f} → 满足条件（分数{c['score']:.0f}）"
            )
        return lines

    def _update_b1_states(self, d: str, warmup: bool = False) -> None:
        """更新全池 B1 状态机（前高后首个 B1 跳过规则）。

        前高锚点 = J 值见顶：J 从 ≥50 高位第一次跌破 50 = 回落开始 = 新周期。
        回落周期内首个 B1 标记跳过（当天不买），之后出现的 B1 直接可买。
        warmup=True（预热期）只更新「见顶→回落」状态，不消费首个 B1 标记，
        首个 B1 一律从回测起点开始计算。
        """
        if not self.skip_first_b1_after_high:
            return
        for sym, ind in self.ind_map.items():
            sidx = self._date_idx(ind, d)
            if sidx < 0:
                continue
            srow = ind.iloc[sidx]
            st = self._b1_state.setdefault(
                sym, {"skip": False, "was_high": False, "below_started": False, "first_skip_date": None}
            )
            j = srow["j"]
            if j >= 50:
                st["was_high"] = True  # J 到高位
            elif st["was_high"]:
                # J 从高位回落到 50 以下：回落开始，开启新周期（首个 B1 待跳过）
                st["below_started"] = True
                st["skip"] = False
                st["first_skip_date"] = None
                st["was_high"] = False
            if not warmup and self.j_consec_buy and j < 20:
                vs = ind["volume"]
                if self._shrink_ok(vs, sidx):
                    if st["below_started"] and not st["skip"]:
                        st["skip"] = True  # 回落周期内首个 B1，标记跳过（当天不买）
                        st["first_skip_date"] = d

    def _exec_buy(self, _log, sym: str, price: float, shares, real_price, cost,
                  d: str, di: int, score: float, strong: bool, ind, idx: int,
                  signal_close: float | None = None) -> float:
        """执行买入（close/open_next 两模式共用）：扣现金、写日志、建持仓。"""
        factor = self._real_factor(sym)
        real_price = price / factor
        j_val = ind.iloc[idx]["j"] if idx >= 0 else float("nan")
        gap_note = f" T+1开盘成交(信号收盘{signal_close:.2f})" if signal_close else ""
        _log("买入", d, sym, shares, real_price, cost,
             f"J={j_val:.1f} 连续缩量 分数{score}{gap_note}")
        self._positions_ref[sym] = {
            "shares": shares, "buy_price": price, "buy_real": real_price,
            "buy_idx": di, "score": score, "peak": price,
            "peak_shares": shares,
            "mode": "strong" if strong else "weak",
        }
        return cost

    def run(self) -> dict:
        self._pending_orders = []
        trade_dates = load_trade_dates(self.start, self.end)
        cash = self.init_cash

        # 清仓日集合：monthly_clear_day=0 用每月最后交易日；>0 用每月该自然日（含）后第一个交易日
        self.month_end_dates = set()
        for i in range(len(trade_dates) - 1):
            if trade_dates[i][:7] != trade_dates[i + 1][:7]:
                self.month_end_dates.add(trade_dates[i])
        if trade_dates:
            self.month_end_dates.add(trade_dates[-1])
        self.monthly_clear_dates = self.month_end_dates
        if self.monthly_clear_day > 0:
            by_month: dict[str, list[str]] = {}
            for _d in trade_dates:
                by_month.setdefault(_d[:7], []).append(_d)
            self.monthly_clear_dates = set()
            for _m, _ds in by_month.items():
                sel = [x for x in _ds if int(x[8:10]) >= self.monthly_clear_day]
                self.monthly_clear_dates.add(sel[0] if sel else _ds[-1])

        # 长假顺延：清仓日跨长假（如 9/30 → 10/8）时挪到节后第一个交易日，持有过节吃节后首日
        if self.hold_through_holiday:
            for _i, _d in enumerate(trade_dates[:-1]):
                if _d not in self.monthly_clear_dates:
                    continue
                _nxt = trade_dates[_i + 1]
                if (date.fromisoformat(_nxt) - date.fromisoformat(_d)).days > self.holiday_gap_days:
                    self.monthly_clear_dates.discard(_d)
                    self.monthly_clear_dates.add(_nxt)
                    self.holiday_clear_dates.add(_nxt)

        # 预热期：回测起点前先跑状态机（不交易，不消费首个B1标记），避免起点一刀切
        if self.skip_first_b1_after_high and self.warmup_days > 0:
            pre = (date.fromisoformat(self.start) - timedelta(days=self.warmup_days * 1.5)).strftime("%Y-%m-%d")
            for wd in load_trade_dates(pre, self.start):
                self._update_b1_states(wd, warmup=True)
        positions: dict[str, dict] = {}  # symbol -> {shares, buy_price, buy_idx, score}
        self._positions_ref = positions  # 供 _exec_buy 读写（open_next 路径）
        self._cash_ref = cash  # 同上，现金引用
        nav_curve = []
        trades = []  # 已平仓记录
        filtered_days = 0  # 行情过滤拦截的开仓日数
        daily_ops: list[dict] = []  # 逐日操作明细（买入/卖出 + 原因）
        judge_lines: list[str] = []  # 逐日判断+操作日志

        def _log(action: str, d: str, sym: str, shares: int, price: float, amount: float, note: str) -> None:
            daily_ops.append({
                "date": d, "action": action, "symbol": sym, "shares": shares,
                "price": price, "amount": amount, "note": note,
            })
            if self.judge_out:
                judge_lines.append(
                    f"[{d}] [操作] {action} {sym} {self.names.get(sym, '')} {shares}股 @{price:.2f} 金额{amount:.0f} — {note}"
                )

        for di, d in enumerate(trade_dates):
            # 0) 大盘强市判定（卖出清仓与买入切换共用）
            strong_day = False
            if self.index_filter:
                _r20 = self._hs300_ret20(d)
                strong_day = _r20 is not None and _r20 >= self.index_max_ret
                if strong_day and self.index_ret5_filter:
                    _r5 = self._hs300_ret5(d)
                    if _r5 is None or _r5 <= 0:
                        strong_day = False
            if self.weak_from_date and d >= self.weak_from_date:
                strong_day = False  # 强制弱市模式（分段时间切换）
            # 1) 卖出检查（T+1：买入当日不可卖出，从次日起检查）
            for sym in list(positions):
                pos = positions[sym]
                ind = self.ind_map[sym]
                idx = self._date_idx(ind, d)
                if idx < 0:
                    continue  # 停牌无法判断，继续持有
                row = ind.iloc[idx]

                # 已标记止损（low 击穿）→ 次日开盘卖出
                if pos.get("pending"):
                    factor = self._real_factor(sym)
                    sell_price = row["open"] / factor
                    reason = pos["pending"]
                    cash += pos["shares"] * sell_price * (1 - FEE_RATE)
                    pnl = (sell_price - pos["buy_price"] / factor) * pos["shares"]
                    _log("卖出", d, sym, pos["shares"], sell_price, pos["shares"] * sell_price,
                         f"{reason}（买入日 {trade_dates[pos['buy_idx']]}，盈亏 {pnl:+.0f}）")
                    trades.append(
                        {"symbol": sym, "buy_date": trade_dates[pos["buy_idx"]], "sell_date": d,
                         "score": pos["score"], "pnl": pnl,
                         "ret": pnl / (pos["buy_price"] / factor * pos["shares"]), "reason": reason}
                    )
                    del positions[sym]
                    continue

                if di <= pos["buy_idx"]:
                    continue  # T+1 限制
                price = row["close"]

                # ② 止损：当日 low 击穿买入价 × (1-5%) 且 当日量 ≥ 20日均量×stop_vol_ma
                #   （缩量下跌视为洗盘，不止损；stop_vol_ma=0 时无条件止损；disable 时完全关闭）
                if (
                    not self.disable_stop_loss
                    and row["low"] <= pos["buy_price"] * (1 - self.stop_loss_pct)
                    and (self.stop_vol_ma == 0 or row["volume"] >= row["vol_ma20"] * self.stop_vol_ma)
                ):
                    pos["pending"] = "止损"
                    continue
                # ⑤ 5 天不盈利：仅第 5 个交易日当天评估（交易日口径，排除休市日）
                #   若第 5 日已盈利，此规则作废，继续持有走其他卖出规则
                if (
                    not self.disable_time_stop
                    and di - pos["buy_idx"] == MAX_HOLD_DAYS
                    and price <= pos["buy_price"]
                ):
                    sell = "5日不盈利"
                else:
                    # ③ 移动止盈：盈利 ≥8% 后，从峰值收盘回撤 3% 止盈
                    pos["peak"] = max(pos.get("peak", pos["buy_price"]), price)
                    if (
                        not self.disable_trailing
                        and pos["peak"] >= pos["buy_price"] * (1 + TRAIL_PROFIT)
                        and price <= pos["peak"] * (1 - TRAIL_BACK)
                    ):
                        sell = "移动止盈"
                    # ④ 量能卖出：保护期（买入后前 2 日）过后 + 盈利中
                    elif (
                        di - pos["buy_idx"] >= MIN_HOLD_FOR_VOL
                        and price > pos["buy_price"]
                        and idx >= 1
                    ):
                        prev = ind.iloc[idx - 1]
                        if (
                            row["close"] < row["open"]
                            and prev["close"] > prev["open"]
                            and row["volume"] > prev["volume"] * self.vol_ratio
                        ):
                            sell = "绿柱放量"
                    # ⑤ 长上影线红柱：盈利中 + 收阳 + 上影线 ≥ 实体 × LONG_SHADOW_BODY_RATIO（滞涨兑现）
                    elif (
                        not self.disable_long_shadow
                        and price > pos["buy_price"]
                        and row["close"] > row["open"]
                        and row["high"] - row["close"] >= (row["close"] - row["open"]) * LONG_SHADOW_BODY_RATIO
                    ):
                        sell = "长上影线"
                    # ⑥ 趋势止盈：分批过的仓位，盈利中收盘跌破 MA10 即清仓（让利润奔跑，破位离场）
                    elif (
                        pos.get("partial")
                        and price > pos["buy_price"]
                        and idx >= 9
                        and row["close"] < ind.iloc[idx - 9:idx + 1]["close"].mean()
                    ):
                        sell = "趋势止盈"
                    else:
                        sell = None
                if sell:
                    factor = self._real_factor(sym)
                    real_price = price / factor
                    # 分批止盈：按「持仓峰值 × 分批比例」固定每次卖出量（每次清一样多）
                    sell_shares = pos["shares"]
                    keep = 0
                    if (
                        self.partial_profit > 0
                        and sell in ("绿柱放量", "长上影线")
                        and price >= pos["buy_price"] * (1 + self.partial_profit)
                    ):
                        batch = int(pos.get("peak_shares", pos["shares"]) * self.partial_sell_fraction / 100) * 100
                        if batch < 100:
                            batch = pos["shares"]  # 峰值太小，一次清完
                        sell_shares = min(batch, pos["shares"])
                        keep = pos["shares"] - sell_shares
                        if keep < 100:
                            sell_shares = pos["shares"]  # 剩余不足一手，直接清仓
                            keep = 0
                    cash += sell_shares * real_price * (1 - FEE_RATE)
                    pnl = (real_price - pos["buy_price"] / factor) * sell_shares
                    tag = f"{sell}分批1/3" if keep else sell
                    _log("卖出", d, sym, sell_shares, real_price, sell_shares * real_price,
                         f"{tag}（买入日 {trade_dates[pos['buy_idx']]}，盈亏 {pnl:+.0f}）")
                    trades.append(
                        {"symbol": sym, "buy_date": trade_dates[pos["buy_idx"]], "sell_date": d,
                         "score": pos["score"], "pnl": pnl,
                         "ret": pnl / (pos["buy_price"] / factor * sell_shares), "reason": sell}
                    )
                    if keep:
                        pos["shares"] = keep
                        pos["partial"] = True  # 已分批，剩余仓位启用回撤保护
                    else:
                        del positions[sym]

            # 强转弱清仓：当日非强市时，清掉强市模式买入的持仓（落袋离场，避免切换后套牢）
            #   （弱市买入的持仓不受影响，继续走盈利才卖逻辑）
            if self.clear_strong_on_weak and not strong_day and positions:
                for sym in list(positions):
                    pos = positions[sym]
                    if pos.get("mode") != "strong":
                        continue
                    ind = self.ind_map[sym]
                    idx = self._date_idx(ind, d)
                    if idx < 0:
                        continue  # 停牌无法卖出，保持持有
                    row = ind.iloc[idx]
                    factor = self._real_factor(sym)
                    real_price = row["close"] / factor
                    cash += pos["shares"] * real_price * (1 - FEE_RATE)
                    pnl = (real_price - pos["buy_price"] / factor) * pos["shares"]
                    _log("卖出", d, sym, pos["shares"], real_price, pos["shares"] * real_price,
                         f"强转弱清仓（买入日 {trade_dates[pos['buy_idx']]}，盈亏 {pnl:+.0f}）")
                    trades.append(
                        {"symbol": sym, "buy_date": trade_dates[pos["buy_idx"]], "sell_date": d,
                         "score": pos["score"], "pnl": pnl,
                         "ret": pnl / (pos["buy_price"] / factor * pos["shares"]), "reason": "强转弱清仓"}
                    )
                    del positions[sym]

            # 月末盈利清仓：每月最后一个交易日，盈利持仓全部清仓落袋，亏损持仓拿住不动
            #   （清仓当天不买入，下月初重新建仓；月末清仓后现金充足，月初可重仓）
            skip_buy_today = self.monthly_profit_clear and d in self.monthly_clear_dates
            if skip_buy_today and self.holiday_clear_allow_buy and d in self.holiday_clear_dates:
                skip_buy_today = False
            if self.monthly_profit_clear and d in self.monthly_clear_dates and positions:
                # 长假顺延的清仓日，卖出资金当日可用，可按参数允许同日买入
                for sym in list(positions):
                    pos = positions[sym]
                    ind = self.ind_map[sym]
                    idx = self._date_idx(ind, d)
                    if idx < 0:
                        continue  # 停牌无法卖出，保持持有
                    row = ind.iloc[idx]
                    factor = self._real_factor(sym)
                    real_price = row["close"] / factor
                    if real_price <= pos["buy_real"]:
                        continue  # 亏损持仓拿住不动
                    cash += pos["shares"] * real_price * (1 - FEE_RATE)
                    pnl = (real_price - pos["buy_price"] / factor) * pos["shares"]
                    _log("卖出", d, sym, pos["shares"], real_price, pos["shares"] * real_price,
                         f"月末盈利清仓（买入日 {trade_dates[pos['buy_idx']]}，盈亏 {pnl:+.0f}）")
                    trades.append(
                        {"symbol": sym, "buy_date": trade_dates[pos["buy_idx"]], "sell_date": d,
                         "score": pos["score"], "pnl": pnl,
                         "ret": pnl / (pos["buy_price"] / factor * pos["shares"]), "reason": "月末盈利清仓"}
                    )
                    del positions[sym]

            # 满仓超期减半：连续满仓达到 reduce_half_full_days 天后，各票卖一半（不足一手则清仓）
            if (
                self.reduce_half_full_days > 0
                and positions
                and self._full_days >= self.reduce_half_full_days
            ):
                for sym in list(positions):
                    pos = positions[sym]
                    ind = self.ind_map[sym]
                    idx = self._date_idx(ind, d)
                    if idx < 0:
                        continue  # 停牌无法卖出，保持持有
                    row = ind.iloc[idx]
                    factor = self._real_factor(sym)
                    real_price = row["close"] / factor
                    if real_price <= pos["buy_real"]:
                        continue  # 只对盈利票减半，亏损持仓继续持有
                    keep = (pos["shares"] // 200) * 100  # 减半保留（向下取整到百股）
                    sell_shares = pos["shares"] - keep
                    if sell_shares <= 0:
                        continue
                    cash += sell_shares * real_price * (1 - FEE_RATE)
                    pnl = (real_price - pos["buy_price"] / factor) * sell_shares
                    _log("卖出", d, sym, sell_shares, real_price, sell_shares * real_price,
                         f"盈利减半（买入日 {trade_dates[pos['buy_idx']]}，盈亏 {pnl:+.0f}）")
                    trades.append(
                        {"symbol": sym, "buy_date": trade_dates[pos["buy_idx"]], "sell_date": d,
                         "score": pos["score"], "pnl": pnl,
                         "ret": pnl / (pos["buy_price"] / factor * sell_shares), "reason": "盈利减半"}
                    )
                    if keep == 0:
                        del positions[sym]
                    else:
                        pos["shares"] = keep
                self._full_days = 0  # 减半后重置满仓计数

            # 2) B1 状态机更新（前高后首个 B1 跳过规则；每日全池，须在买入前）
            self._update_b1_states(d)

            # 3) 行情过滤：index_filter 开启时要求沪深300 close > MA20 才开仓；no_buy_dates 冷却期内禁止买入
            #   （index_filter=0 表示不启用大盘过滤，此时不应被 MA20 拦截——裸跑引擎语义与配置一致）
            in_cooldown = d in self.no_buy_dates
            market_blocked = self.index_filter and not self.market_ok.get(d, False)

            # 3.5) T+1 开盘执行昨日挂单（exec_price="open_next" 实盘口径）：
            #   昨日收盘选出的订单今日开盘价成交；开盘高于信号收盘×(1+gap) 放弃（追高保护）
            if self.exec_price == "open_next" and self._pending_orders:
                pending_orders = self._pending_orders
                self._pending_orders = []
                if not (market_blocked or in_cooldown or skip_buy_today):
                    executable = []
                    pending_symbols = set()
                    current_total_slots = self.max_total_positions
                    current_min_buy_ratio = self.min_buy_ratio
                    current_buy_ratio = self.max_daily_buy_ratio
                    current_use_weak = not strong_day
                    if self.weak_from_date and d < self.weak_from_date:
                        current_use_weak = False
                    if current_use_weak:
                        if self.weak_max_total_positions > 0:
                            current_total_slots = self.weak_max_total_positions
                        if self.weak_min_buy_ratio > 0:
                            current_min_buy_ratio = self.weak_min_buy_ratio
                        if self.max_daily_buy_ratio_weak > 0:
                            current_buy_ratio = self.max_daily_buy_ratio_weak
                    for od in pending_orders:
                        sym = od["symbol"]
                        ind = self.ind_map[sym]
                        idx = self._date_idx(ind, d)
                        if idx < 0:
                            self._pending_orders.append(od)  # 停牌顺延
                            continue
                        if sym in positions or sym in pending_symbols:
                            continue
                        if self.clear_strong_on_weak and od["strong"] and not strong_day:
                            continue
                        open_price = ind.iloc[idx]["open"]
                        if self.open_gap_max > 0 and open_price > od["signal_close"] * (1 + self.open_gap_max):
                            continue  # 高开超限，放弃
                        executable.append((od, ind, idx, open_price))
                        pending_symbols.add(sym)
                    total_score = sum(od["score"] for od, _, _, _ in executable)
                    equity_now = cash
                    for sym0, pos0 in positions.items():
                        ind0 = self.ind_map[sym0]
                        idx0 = self._date_idx(ind0, d)
                        if idx0 >= 0:
                            equity_now += pos0["shares"] * ind0.iloc[idx0]["close"] / self._real_factor(sym0)
                        else:
                            equity_now += pos0["shares"] * pos0["buy_price"] / self._real_factor(sym0)
                    opening_cash = cash
                    for od, ind, idx, open_price in executable:
                        if current_total_slots > 0 and len(positions) >= current_total_slots:
                            break
                        factor = self._real_factor(od["symbol"])
                        real_price = open_price / factor
                        budget = opening_cash
                        if current_buy_ratio > 0:
                            budget = min(budget, equity_now * current_buy_ratio)
                        alloc = budget * od["score"] / total_score
                        if current_min_buy_ratio > 0 and alloc + 1e-9 * equity_now < equity_now * current_min_buy_ratio:
                            continue
                        shares = int(alloc / real_price / 100) * 100
                        if shares < 100:
                            continue
                        cost = shares * real_price
                        if cost > cash:
                            continue
                        cost = self._exec_buy(
                            _log, od["symbol"], open_price, shares, real_price, cost, d, di,
                            od["score"], od["strong"], ind, idx,
                            signal_close=od["signal_close"],
                        )
                        cash -= cost
                        self._cash_ref = cash

            if market_blocked or in_cooldown:
                filtered_days += 1
            else:
                if strong_day and self.index_strong_buy:
                    # 大盘强势：不空仓，买强势方向（板块强度≥中位且近20日上涨的活跃票）
                    cands = [c for c in self._strong_candidates(d) if c["symbol"] not in positions]
                else:
                    cands = [c for c in self.select_on(d) if c["symbol"] not in positions]
                    if self.skip_first_b1_after_high:
                        # 只允许「回落周期首个 B1 已跳过（且非当日）」后的再次 B1
                        cands = [c for c in cands
                                 if self._b1_state.get(c["symbol"], {}).get("skip")
                                 and self._b1_state.get(c["symbol"], {}).get("first_skip_date") != d]
                    if self.max_positions > 0:
                        cands = cands[: self.max_positions]  # 按分数排序，只取前 N 只
                # 强市/弱市动态切换：强市用 v7 结构（不限持仓/重仓），弱市用 v5 结构（持仓上限/轻仓）
                #   weak_from_date 之前不启用弱市参数组（分段切换场景：前段全程强市参数）
                use_weak = not strong_day
                if self.weak_from_date and d < self.weak_from_date:
                    use_weak = False
                total_slots = self.max_total_positions
                min_buy_r = self.min_buy_ratio
                if use_weak and self.weak_max_total_positions > 0:
                    total_slots = self.weak_max_total_positions
                if use_weak and self.weak_min_buy_ratio > 0:
                    min_buy_r = self.weak_min_buy_ratio
                if total_slots > 0:
                    slots = total_slots - len(positions)
                    if slots < 0:
                        # 持仓数超过当前模式上限（如强市转弱市后持仓未收敛）→ 不加仓不买新，等自然减仓
                        cands = []
                    elif slots == 0:
                        # 持仓已满：对已有持仓分批加仓（按买入分数占比，用当日收盘价）
                        cands = []
                        for sym in list(positions):
                            ind = self.ind_map[sym]
                            idx = self._date_idx(ind, d)
                            if idx < 0:
                                continue  # 停牌不加仓
                            cands.append({"symbol": sym, "score": positions[sym]["score"],
                                          "price": ind.iloc[idx]["close"]})
                    else:
                        cands = cands[: min(len(cands), slots)]
                filtered_cands = []
                for c in cands:
                    ind = self.ind_map[c["symbol"]]
                    idx = self._date_idx(ind, d)
                    if c["price"] <= 0 or idx < 0:
                        continue
                    if not self._passes_buy_filters(c["symbol"], ind, idx, d, strong_day):
                        continue
                    filtered_cands.append(c)
                cands = filtered_cands
                if cands and cash > 0 and not skip_buy_today:
                    # 每日买入预算：默认全部现金；开启仓位控制时上限 = 当日净值 × max_daily_buy_ratio
                    equity_now = cash
                    for sym0, pos0 in positions.items():
                        ind0 = self.ind_map[sym0]
                        idx0 = self._date_idx(ind0, d)
                        factor0 = self._real_factor(sym0)
                        if idx0 >= 0:
                            equity_now += pos0["shares"] * ind0.iloc[idx0]["close"] / factor0
                        else:
                            equity_now += pos0["shares"] * pos0["buy_price"] / factor0  # 停牌按买入价计
                    buy_budget = cash
                    ratio = self.max_daily_buy_ratio
                    if use_weak and self.max_daily_buy_ratio_weak > 0:
                        ratio = self.max_daily_buy_ratio_weak
                    if ratio > 0:
                        # 强市重仓、弱市轻仓：大盘强势日用重仓预算，否则用轻仓预算
                        buy_budget = min(buy_budget, equity_now * ratio)
                    total_score = sum(c["score"] for c in cands)
                    if total_score <= 0:
                        cands = []  # 全部离最低价太远，分数为 0，不买入
                    for c in cands:
                        ind = self.ind_map[c["symbol"]]
                        idx = self._date_idx(ind, d)
                        price = c["price"]
                        if self.exec_price == "open_next":
                            # T+1 开盘成交：T 日只挂单，价格/缺口判定推迟到明日开盘
                            if c["symbol"] in positions or any(
                                order["symbol"] == c["symbol"] for order in self._pending_orders
                            ):
                                continue
                            self._pending_orders.append({
                                "symbol": c["symbol"], "score": c["score"],
                                "signal_close": price, "strong": strong_day,
                            })
                            continue
                        factor = self._real_factor(c["symbol"])
                        real_price = price / factor
                        alloc = buy_budget * c["score"] / total_score
                        if min_buy_r > 0 and alloc + 1e-9 * equity_now < equity_now * min_buy_r:
                            continue  # 单笔金额低于最小仓位，不买（防碎仓）
                        shares = int(alloc / real_price / 100) * 100
                        if shares < 100:
                            continue
                        cost = shares * real_price
                        if cost > cash:
                            continue  # 预算按分数占比分配，逐只取整后现金不足则跳过
                        cash -= cost
                        if c["symbol"] in positions:
                            # 分批加仓：合并股数，保留原买入日/成本（盈利判断基准不变）
                            positions[c["symbol"]]["shares"] += shares
                            positions[c["symbol"]]["peak_shares"] = max(
                                positions[c["symbol"]].get("peak_shares", 0), positions[c["symbol"]]["shares"])
                            _log("加仓", d, c["symbol"], shares, real_price, cost,
                                 f"分批加仓（分数{c['score']}）")
                            continue
                        self._exec_buy(_log, c["symbol"], price, shares, real_price, cost, d, di,
                                       c["score"], strong_day, ind, idx)

            # 3) 当日净值
            equity = cash
            for sym, pos in positions.items():
                ind = self.ind_map[sym]
                idx = self._date_idx(ind, d)
                factor = self._real_factor(sym)
                if idx >= 0:
                    equity += pos["shares"] * ind.iloc[idx]["close"] / factor
                else:
                    equity += pos["shares"] * pos["buy_price"] / factor  # 停牌按买入价计
            self._cash_ref = cash  # 同步现金到 _exec_buy 引用（open_next 路径）
            nav_curve.append({"date": d, "nav": equity})
            if self.reduce_half_full_days > 0:
                pos_value = equity - cash
                if equity > 0 and pos_value / equity >= self.full_pos_ratio:
                    self._full_days += 1
                else:
                    self._full_days = 0
            if self.judge_out:
                judge_lines.extend(self._judge_lines_for(d, self.select_on(d)))
                judge_lines.append(f"[{d}] [净值] {equity:,.0f}")
                judge_lines.append("")

        if self.judge_out:
            with open(self.judge_out, "w", encoding="utf-8") as f:
                f.write("\n".join(judge_lines))

        # 自动记录到回测台账（data/backtest_records.md / .jsonl），记录失败不影响回测本身
        summary = summarize(nav_curve, trades, self.init_cash)
        try:
            record_backtest(self.record_label, self, summary, notes=self.record_notes)
        except Exception as exc:
            print(f"[warn] 回测记录写入失败: {exc}")

        return {
            "nav_curve": nav_curve, "trades": trades,
            "positions": positions, "final_cash": cash,
            "filtered_days": filtered_days, "daily_ops": daily_ops,
            "judge_lines": judge_lines,
            "names": dict(self.names),
            "summary": summary,
        }


def report(result: dict, init_cash: float | None = None) -> None:
    """打印回测报告。init_cash 缺省时优先用 run() 内存的实际初始资金（summary），否则用模块常量。"""
    nav = pd.DataFrame(result["nav_curve"])
    trades = result["trades"]
    final = nav.iloc[-1]["nav"]
    if init_cash is None:
        summary = result.get("summary") or {}
        init_cash = summary.get("init_cash") or INIT_CASH
    total_ret = final / init_cash - 1
    days = len(nav)
    annual = (1 + total_ret) ** (252 / max(days, 1)) - 1
    # 最大回撤
    peak = nav["nav"].cummax()
    mdd = ((nav["nav"] - peak) / peak).min() * 100
    wins = [t for t in trades if t["pnl"] > 0]
    print("=" * 56)
    print(f"回测区间: {nav.iloc[0]['date']} ~ {nav.iloc[-1]['date']}（{days} 个交易日）")
    print(f"初始资金: {init_cash:,.0f}  期末净值: {final:,.2f}")
    print(f"总收益: {total_ret * 100:+.2f}%   年化: {annual * 100:+.2f}%")
    print(f"最大回撤: {mdd:.2f}%   交易次数: {len(trades)}")
    if result.get("filtered_days"):
        print(f"行情过滤拦截开仓日: {result['filtered_days']}/{days} 天")
    if trades:
        print(f"盈利笔数: {len(wins)}/{len(trades)}  胜率: {len(wins) / len(trades) * 100:.1f}%")
        avg_hold = (
            sum(
                (pd.to_datetime(t["sell_date"]) - pd.to_datetime(t["buy_date"])).days
                for t in trades
            )
            / len(trades)
        )
        print(f"平均持仓: {avg_hold:.1f} 天")
        from collections import Counter
        print("卖出原因分布:", dict(Counter(t["reason"] for t in trades)))
    print(f"期末持仓: {len(result['positions'])} 只")
    print()
    print("=== 已平仓交易 ===")
    names = result.get("names") or {}
    print(f"{'代码':<8}{'名称':<10}{'买入日':<12}{'卖出日':<12}{'分数':<6}{'盈亏':<10}{'收益%':<8}{'原因'}")
    for t in sorted(trades, key=lambda x: x["sell_date"]):
        print(f"{t['symbol']:<8}{names.get(t['symbol'], ''):<10}{t['buy_date']:<12}{t['sell_date']:<12}{t['score']:<6}{t['pnl']:>+8.0f}{t['ret']*100:>+7.1f}%  {t['reason']}")
    print()
    print("=== 期末持仓 ===")
    for sym, pos in result["positions"].items():
        print(f"{sym} {names.get(sym, '')}: {pos['shares']} 股 @ {pos.get('buy_real', pos['buy_price']):.2f}（分数 {pos['score']}）")
    # 净值曲线写 CSV 供查看
    out = "data/backtest_nav.csv"
    nav.to_csv(out, index=False)
    print(f"\n净值曲线已写入: {out}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default="2026-07-06")
    parser.add_argument("--end", default="2026-09-04")
    args = parser.parse_args()

    settings = get_settings()
    engine = DataEngine(settings)
    strategy = ZGeStrategy(engine=engine, settings=settings)
    bt = Backtester(strategy, args.start, args.end)
    print(f"预计算完成：{len(bt.ind_map)} 只股票指标，回测 {args.start} ~ {args.end}")
    result = bt.run()
    report(result)


if __name__ == "__main__":
    main()
