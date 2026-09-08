"""Z哥少妇战法策略：B1 信号选股（白线/黄线趋势过滤 + KDJ 超卖 + 缩量回调 + N型上移）。

策略来源：Z哥交易体系「少妇战法」六步闭环中的 B1 入场信号。
本策略只做选股（入场信号），止损/止盈/清仓等持仓管理不在此处实现。

质量分体系（2026-09-05 加入）：
- 基础分（40）：趋势强度 + 回调健康度 + 信号新鲜度
- 共振分（60）：近5日内命中海龟/均量/高紧旗形/涨停洗盘/RPS 等策略信号
- 一票否决：ST、距10日高点回调超过 15%
- 同板块最多保留 3 只（baostock 行业字段去重）
"""

import pandas as pd

from sequoia_x.core.logger import get_logger
from sequoia_x.notify.stock_names import get_stock_names
from sequoia_x.strategy.base import BaseStrategy

logger = get_logger(__name__)


class ZGeStrategy(BaseStrategy):
    """Z哥少妇战法 B1 选股策略。

    选股条件（全部向量化）：
    1. 择时过滤：白线（EMA(EMA(C,10),10)）> 黄线（BBI=(MA14+MA28+MA57+MA114)/4）
    2. B1 信号：KDJ J 值 ≤ 12（超卖），当日缩量（量 < 前日 × 0.8 且 < 20日均量 × 0.9）
    3. N 型上移：近期低点不断抬高（higher lows）
    4. MACD 否决：非死叉/顶背离

    Attributes:
        webhook_key: 路由到 'zge' 专属飞书机器人。
    """

    webhook_key: str = "zge"
    _MIN_BARS: int = 130  # 至少需要 130 根 K 线（MA114 + MACD 预热）
    _MAX_GAP_DAYS: int = 15  # 最近 K 线间最大允许间隔（天）；国庆/春节长假可超 7 天，超过视为数据断层
    _SIGNAL_WINDOW: int = 11  # B1 信号窗口（交易日）；自选池口径放宽，容纳突破后 10 日内的深超卖
    _MIN_SCORE: int = 40  # 质量分入选门槛（自选池放宽）
    _MAX_DRAWDOWN: float = 15.0  # 距 10 日高点最大回调（%），超过视为突破失败
    _SECTOR_CAP: int = 3  # 同板块最多入选数量

    @staticmethod
    def _load_watchlist(path: str = "data/watchlist.txt") -> set[str]:
        """读取自选股清单（代码 名称，Tab 分隔），提取 6 位 A 股代码。"""
        import re

        codes = set()
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    m = re.match(r"(SH|SZ)(\d{6})", line.strip())
                    if m:
                        codes.add(m.group(2))
        except FileNotFoundError:
            logger.warning(f"自选股清单不存在：{path}，将使用全市场")
        return codes

    def _has_data_gap(self, df: pd.DataFrame) -> bool:
        """检测尾部 K 线是否断层（如增量拉取失败导致中间日期缺失）。

        断裂的 K 线上计算的指标全部失真，必须跳过。
        """
        dates = pd.to_datetime(df["date"])
        gap = (dates.iloc[-1] - dates.iloc[-2]).days
        if gap > self._MAX_GAP_DAYS:
            logger.warning(
                f"K线断层：最后两根间隔 {gap} 天（{df['date'].iloc[-2]} -> {df['date'].iloc[-1]}），跳过"
            )
            return True
        return False

    def _indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        """向量化计算全部技术指标，返回副本。"""
        out = df.copy()
        close = out["close"]

        # 白线（牵牛绳，短期趋势）：EMA(EMA(C,10),10)
        out["white"] = close.ewm(span=10, adjust=False).mean().ewm(span=10, adjust=False).mean()
        # 黄线（牛的方向，中期趋势）：BBI = (MA14+MA28+MA57+MA114)/4
        bbi = sum(close.rolling(w).mean() for w in (14, 28, 57, 114)) / 4
        out["yellow"] = bbi
        out["trend_up"] = out["white"] > out["yellow"]

        # MACD（12,26,9），否决条件：当日死叉
        ema12 = close.ewm(span=12, adjust=False).mean()
        ema26 = close.ewm(span=26, adjust=False).mean()
        out["dif"] = ema12 - ema26
        out["dea"] = out["dif"].ewm(span=9, adjust=False).mean()
        out["macd_dead_cross"] = (out["dif"] < out["dea"]) & (out["dif"].shift(1) >= out["dea"].shift(1))

        # KDJ(9,3,3)，J = 3K - 2D
        low9 = out["low"].rolling(9).min()
        high9 = out["high"].rolling(9).max()
        rsv = (close - low9) / (high9 - low9).replace(0, pd.NA) * 100
        out["k"] = rsv.ewm(com=2, adjust=False).mean()
        out["d"] = out["k"].ewm(com=2, adjust=False).mean()
        out["j"] = 3 * out["k"] - 2 * out["d"]
        out["j_oversold"] = out["j"] <= 12

        # 缩量回调：当日量 < 前日量 × 0.8 且 < 20日均量 × 0.9
        # （双条件避免放量阴线抬高基准导致的假缩量）
        out["vol_ma20"] = out["volume"].rolling(20).mean()
        out["vol_shrink"] = (out["volume"] < out["volume"].shift(1) * 0.8) & (
            out["volume"] < out["vol_ma20"] * 0.9
        )

        # N 型上移：前 20 日高点被突破后回调（higher lows）
        out["prev_high20"] = out["high"].shift(1).rolling(20).max()
        out["prev_low20"] = out["low"].shift(1).rolling(20).min()
        out["broke_high"] = out["high"] > out["prev_high20"]
        out["n_shape"] = out["broke_high"] & (out["close"] < out["prev_high20"]) & (out["low"] > out["prev_low20"])

        return out

    def _base_score(self, ind: pd.DataFrame) -> int:
        """ZGe 信号自身质量：趋势强度 + 回调健康度 + 信号新鲜度（上限 40）。"""
        last = ind.iloc[-1]
        # 趋势强度：白黄线间距（%），越大趋势越强
        gap_pct = (last["white"] - last["yellow"]) / last["yellow"] * 100
        trend = 15 if gap_pct >= 5 else (10 if gap_pct >= 3 else 5)
        # 回调健康度：距 10 日高点回调（%），3~8% 为健康回踩
        hi10 = ind["high"].tail(10).max()
        dd = (hi10 - last["close"]) / hi10 * 100
        retrace = 15 if 3 <= dd <= 8 else (8 if dd <= 12 else 0)
        # 信号新鲜度：最近一次 J 超卖距今几个交易日，越近越新鲜
        tail = ind.tail(self._SIGNAL_WINDOW)
        j_dates = tail.index[tail["j_oversold"]]
        if len(j_dates):
            j_age = tail.index[-1] - j_dates[-1]
            fresh = 10 if j_age == 0 else (6 if j_age == 1 else 2)
        else:
            fresh = 0
        return trend + retrace + fresh

    def _resonance_score(self, df: pd.DataFrame) -> int:
        """近 _SIGNAL_WINDOW 日内命中其他策略信号的共振加分（上限 60）。

        命中的是历史停用策略的核心信号：海龟（20日新高突破）、RPS（120日
        相对强度90分位）、高紧旗形（40日强动量+10日收敛）、均量（金叉+放量
        1.5倍）、涨停洗盘。多策略共振代表该回调处于强趋势中。
        """
        score = 0
        n = len(df)
        start = max(0, n - 1 - self._SIGNAL_WINDOW)
        seg = df.iloc[start:]
        close, high, low, opn, vol, amt = seg["close"], seg["high"], seg["low"], seg["open"], seg["volume"], seg["turnover"]

        # 海龟：当日 close > 前20日 high 最大 且 成交额过亿
        for i in range(len(seg)):
            pos = start + i
            if pos >= 20 and close.iloc[i] > df["high"].iloc[pos - 20:pos].max() and amt.iloc[i] > 1e8:
                score += 20
                break

        # RPS 近似：close 高于过去 120 日收盘的 90 分位
        for i in range(len(seg)):
            pos = start + i
            if pos >= 120 and close.iloc[i] >= df["close"].iloc[pos - 119:pos].quantile(0.90):
                score += 20
                break

        # 高紧旗形：40 日区间涨幅 > 60% 且 10 日振幅 < 15%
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

        # 均量：MA5 上穿 MA20 且 当日量 > 20日均量 × 1.5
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

        # 涨停洗盘：昨日涨停 + 今日收阴 + 放量 2 倍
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

    @staticmethod
    def _get_industries(symbols: list[str]) -> dict[str, str]:
        """通过 baostock 查询候选股所属行业（{code: 行业}）。"""
        if not symbols:
            return {}
        import baostock as bs

        lg = bs.login()
        if lg.error_code != "0":
            logger.error(f"baostock 登录失败: {lg.error_msg}")
            return {}
        try:
            rs = bs.query_stock_industry()
            mapping = {}
            while rs.next():
                row = rs.get_row_data()  # [updateDate, code, code_name, industry, ...]
                if len(row) >= 4:
                    mapping[row[1].split(".")[-1]] = row[3]
            return {s: mapping.get(s, "") for s in symbols}
        except Exception as exc:
            logger.warning(f"获取行业信息失败：{exc}")
            return {}
        finally:
            bs.logout()

    def run(self) -> list[str]:
        """
        遍历全市场：B1 候选 → ST/深回调否决 → 质量分 → 板块去重 → 排序返回。

        Returns:
            满足条件的股票代码列表（按质量分降序）。
        """
        # 候选池限定为自选股 ∩ 本地库（自选清单缺失时退化为全市场）
        watchlist = self._load_watchlist()
        symbols = [s for s in self.engine.get_local_symbols() if not watchlist or s in watchlist]
        logger.info(f"候选池：自选股 {len(symbols)} 只" + ("" if watchlist else "（清单缺失，使用全市场）"))
        candidates: dict[str, pd.DataFrame] = {}

        for symbol in symbols:
            try:
                df = self.engine.get_ohlcv(symbol)
                if len(df) < self._MIN_BARS:
                    continue
                if self._has_data_gap(df):
                    continue

                ind = self._indicators(df)
                last = ind.iloc[-1]

                # 择时过滤：白线 > 黄线（牛绳未断）
                if not last["trend_up"]:
                    continue
                # MACD 否决：当日死叉不选
                if last["macd_dead_cross"]:
                    continue

                # 信号窗口内 B1：J 超卖、缩量回调、N 型上移先后出现即可
                tail = ind.tail(self._SIGNAL_WINDOW)
                if tail["j_oversold"].any() and tail["vol_shrink"].any() and tail["n_shape"].any():
                    candidates[symbol] = df

            except Exception as exc:
                logger.warning(f"[{symbol}] ZGeStrategy 计算失败：{exc}")
                continue

        if not candidates:
            logger.info("ZGeStrategy 选出 0 只股票")
            return []

        # ST 一票否决
        names = get_stock_names(list(candidates))
        st_list = [s for s in candidates if "ST" in names[s].upper()]
        for s in st_list:
            del candidates[s]
        if st_list:
            logger.info(f"剔除 ST：{', '.join(st_list)}")

        # 打分 + 深回调一票否决
        rows: list[dict] = []
        for symbol, df in candidates.items():
            ind = self._indicators(df)
            last = ind.iloc[-1]
            hi10 = ind["high"].tail(10).max()
            drawdown = (hi10 - last["close"]) / hi10 * 100
            base = self._base_score(ind)
            res = self._resonance_score(df)
            rows.append(
                {"symbol": symbol, "base": base, "res": res,
                 "total": base + res, "drawdown": drawdown}
            )
        deep_dd = [r for r in rows if r["drawdown"] > self._MAX_DRAWDOWN]
        rows = [r for r in rows if r["drawdown"] <= self._MAX_DRAWDOWN]
        if deep_dd:
            logger.info(f"剔除深回调：{', '.join(r['symbol'] for r in deep_dd)}")

        rows.sort(key=lambda r: r["total"], reverse=True)

        # 板块去重（同板块最多 _SECTOR_CAP 只）
        industries = self._get_industries([r["symbol"] for r in rows])
        sector_cnt: dict[str, int] = {}
        selected: list[str] = []
        for r in rows:
            if r["total"] < self._MIN_SCORE:
                continue
            sector = industries.get(r["symbol"], "")
            if sector and sector_cnt.get(sector, 0) >= self._SECTOR_CAP:
                continue
            sector_cnt[sector] = sector_cnt.get(sector, 0) + 1
            selected.append(r["symbol"])

        logger.info(f"ZGeStrategy 选出 {len(selected)} 只股票（质量分≥{self._MIN_SCORE}）")
        for r in rows:
            if r["symbol"] in selected:
                sector = industries.get(r["symbol"], "未知")
                logger.info(
                    f"  ★ {r['symbol']} {names[r['symbol']]} 总分{r['total']} "
                    f"(基础{r['base']}+共振{r['res']}) 回调{r['drawdown']:.1f}% [{sector}]"
                )
        return selected
