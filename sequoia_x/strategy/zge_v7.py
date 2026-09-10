"""ZGe V7 最终版选股策略（2026-09-07 定型，与回测引擎 backtest_zge.py 规则一致）。

选股链：
1. 超卖信号：J < 20 且 连续 3 日量递减 且 当日量 < 20日均量 × 1.0
2. 深跌过滤：距 60 日高点回撤 ≥ 25%（避开下跌初期接飞刀）
3. 放量排除：近 5 日出现任何量 > 20日均量 × 1.2 的放量日（无论涨跌）即不选
4. 强市分支：沪深300 近20日涨幅 ≥ 2% 时改买强势方向
   （板块强度≥当日中位 + 近20日上涨 + 当日量≥5日均量 + 当日非大阴线）
5. 分数：距近 3M/6M 最低收盘价，score = max(0, 100 - pct*2)，分数 0 不入选
   （贴 3M 低点 ≤10% 视为「底→高→回落后的新底」，基准改用 3M 低点，忽略老 6M 底）
6. ST 排除

与旧 ZGeStrategy（J≤12 + 双条件缩量 + N型 + 质量分共振体系）完全独立。
"""

import json
import os
import re
from datetime import timedelta

import pandas as pd

from sequoia_x.core.logger import get_logger
from sequoia_x.notify.stock_names import get_stock_names
from sequoia_x.strategy.base import BaseStrategy

logger = get_logger(__name__)

_INDUSTRY_MAP = "data/industry_map.json"  # 回测生成的自选池行业缓存


class ZGeV7Strategy(BaseStrategy):
    """ZGe V7 最终版选股策略（自选池超卖反转 + 强市强势方向）。"""

    webhook_key: str = "zge"
    _MIN_BARS: int = 130
    _MAX_GAP_DAYS: int = 15
    _J_THRESHOLD: float = 20.0  # J < 20
    _CONSEC_DAYS: int = 3  # 连续缩量天数
    _VOL_MA_RATIO: float = 1.0  # 当日量 < 20日均量 × 1.0
    _DEEP_DD: float = 0.25  # 距 60 日高回撤 ≥ 25%
    _VOL_SPIKE: float = 1.2  # 近 5 日放量日阈值（无论涨跌）
    _INDEX_MAX_RET: float = 0.02  # 沪深300 近20日涨幅 ≥ 2% 判定强市
    _STRONG_CAP: int = 3  # 每次输出最多票数
    _SCORE_FRESH_PCT: float = 10.0  # 距 3M 低点 ≤ 此百分比视为「回落后的新底」，忽略老 6M 底
    _SKIP_FIRST_B1: bool = True  # 前高后首个 B1 跳过（与回测一致）

    def __init__(self, engine, settings) -> None:
        super().__init__(engine, settings)
        self._hs300: dict[str, float] = {}
        self._hs300_dates: list[str] = []
        self._industry_map: dict[str, str] = self._load_industry_map()
        self._market_cap: dict[str, float] = self._load_market_cap()

    @staticmethod
    def _load_industry_map() -> dict[str, str]:
        try:
            with open(_INDUSTRY_MAP, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            logger.warning(f"行业缓存不存在：{_INDUSTRY_MAP}，强势方向分支将退化为无板块过滤")
            return {}

    @staticmethod
    def _load_market_cap() -> dict[str, float]:
        try:
            with open("data/market_cap.json", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            logger.warning("市值缓存不存在：data/market_cap.json，同分候选按原顺序")
            return {}

    @staticmethod
    def _load_watchlist(path: str = "data/watchlist.txt") -> set[str]:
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
        dates = pd.to_datetime(df["date"])
        gap = (dates.iloc[-1] - dates.iloc[-2]).days
        if gap > self._MAX_GAP_DAYS:
            logger.warning(
                f"K线断层：最后两根间隔 {gap} 天（{df['date'].iloc[-2]} -> {df['date'].iloc[-1]}），跳过"
            )
            return True
        return False

    def _is_stale(self, df: pd.DataFrame, latest_date: str) -> bool:
        """最后 K 线日期与库内最新交易日不一致 → 数据陈旧，跳过。"""
        if df["date"].iloc[-1] != latest_date:
            logger.debug(f"数据陈旧：最后 K 线 {df['date'].iloc[-1]} ≠ 最新交易日 {latest_date}，跳过")
            return True
        return False

    def _shrink_ok(self, vs: pd.Series, idx: int) -> bool:
        """连续 _CONSEC_DAYS 日量递减（与回测 _shrink_ok 严格模式一致）。"""
        if idx < self._CONSEC_DAYS:
            return False
        return all(vs.iloc[idx - k] < vs.iloc[idx - k - 1] for k in range(self._CONSEC_DAYS))

    def _should_skip_b1(self, ind: pd.DataFrame, idx: int) -> bool:
        """前高后首个 B1 跳过（与回测 _update_b1_states 语义一致）。

        J 从 ≥50 回落到 50 以下 = 新回落周期，周期内首个 B1（J<20 + 连续缩量）
        跳过不买，之后的 B1 可买。从 K 线历史正向回放状态机，判断当前日
        是否为周期内首个 B1。
        """
        if not self._SKIP_FIRST_B1:
            return False
        was_high = False
        below_started = False
        first_b1_done = False  # 当前回落周期内首个 B1 已出现在之前的交易日
        vs = ind["volume"]
        for i in range(idx + 1):
            j = ind.iloc[i]["j"]
            if j >= 50:
                was_high = True  # J 到高位
            elif was_high:
                # J 从高位回落到 50 以下：新回落周期
                below_started = True
                first_b1_done = False
                was_high = False
            if below_started and j < self._J_THRESHOLD and self._shrink_ok(vs, i):
                if not first_b1_done:
                    if i == idx:
                        return True  # 当前日是周期内首个 B1 → 跳过
                    first_b1_done = True
        return False

    def _indicators(self, df: pd.DataFrame) -> pd.DataFrame:
        """向量化指标：J 值 + 20日均量（与回测引擎一致）。"""
        out = df.copy()
        close = out["close"]
        low9 = out["low"].rolling(9).min()
        high9 = out["high"].rolling(9).max()
        rsv = (close - low9) / (high9 - low9).replace(0, pd.NA) * 100
        out["k"] = rsv.ewm(com=2, adjust=False).mean()
        out["d"] = out["k"].ewm(com=2, adjust=False).mean()
        out["j"] = 3 * out["k"] - 2 * out["d"]
        out["vol_ma20"] = out["volume"].rolling(20).mean()
        return out

    def _hs300_ret20(self) -> float | None:
        """沪深300 近 20 交易日涨幅（懒加载日线）。"""
        if not self._hs300:
            import baostock as bs
            import sqlite3

            db_path = self.engine.db_path
            with sqlite3.connect(db_path) as conn:
                row = conn.execute("SELECT MAX(date) FROM stock_daily").fetchone()
            end = row[0] if row and row[0] else ""
            pre = (pd.Timestamp(end) - timedelta(days=60)).strftime("%Y-%m-%d")
            lg = bs.login()
            try:
                rs = bs.query_history_k_data_plus(
                    "sh.000300", "date,close", start_date=pre, end_date=end, frequency="d")
                while rs.error_code == "0" and rs.next():
                    r = rs.get_row_data()
                    if r[1]:
                        self._hs300[r[0]] = float(r[1])
            finally:
                bs.logout()
            self._hs300_dates = sorted(self._hs300)
        if not self._hs300_dates:
            return None
        d = self._hs300_dates[-1]
        i = self._hs300_dates.index(d)
        if i < 20:
            return None
        return self._hs300[d] / self._hs300[self._hs300_dates[i - 20]] - 1

    def _sector_strength(self, industry: str, rets: dict[str, float]) -> float | None:
        """板块近 20 日平均涨幅（同行业成分股均值）。"""
        vals = [r for s, r in rets.items() if self._industry_map.get(s) == industry]
        return sum(vals) / len(vals) if vals else None

    def run(self) -> list[str]:
        import sqlite3

        watchlist = self._load_watchlist()
        symbols = [s for s in self.engine.get_local_symbols() if not watchlist or s in watchlist]
        logger.info(f"候选池：自选股 {len(symbols)} 只")

        # 库内最新交易日，用于过滤陈旧数据（同步失败/停牌导致最后 K 线非当日）
        with sqlite3.connect(self.engine.db_path) as conn:
            row = conn.execute("SELECT MAX(date) FROM stock_daily").fetchone()
        latest_date = row[0] if row and row[0] else ""

        r20 = self._hs300_ret20()
        strong = r20 is not None and r20 >= self._INDEX_MAX_RET
        logger.info(f"沪深300 近20日涨幅 {r20*100 if r20 else 0:+.1f}% → {'强市·买强势方向' if strong else '弱市·买超卖信号'}")

        bars: dict[str, pd.DataFrame] = {}
        for symbol in symbols:
            try:
                df = self.engine.get_ohlcv(symbol)
                if len(df) < self._MIN_BARS:
                    continue
                if self._has_data_gap(df):
                    continue
                if latest_date and self._is_stale(df, latest_date):
                    continue
                bars[symbol] = df
            except Exception as exc:
                logger.warning(f"[{symbol}] 计算失败：{exc}")
                continue

        rows: list[dict] = []
        rets: dict[str, float] = {}
        for symbol, df in bars.items():
            ind = self._indicators(df)
            last = ind.iloc[-1]
            idx = len(ind) - 1
            if idx < self._CONSEC_DAYS:
                continue
            # 近 20 日涨幅（强势方向与板块强度共用）
            if idx >= 20:
                rets[symbol] = last["close"] / ind.iloc[idx - 20]["close"] - 1

        # 行业强度中位数（强市分支用）：先算每个行业的平均涨幅，再取行业间中位数
        # 与回测 _sector_median 口径一致，避免大行业个股数量稀释中位数
        sector_median: float | None = None
        if strong and self._industry_map:
            industry_rets: dict[str, list[float]] = {}
            for s, r in rets.items():
                ind_name = self._industry_map.get(s)
                if ind_name:
                    industry_rets.setdefault(ind_name, []).append(r)
            industry_avgs = [sum(v) / len(v) for v in industry_rets.values()]
            if industry_avgs:
                sector_median = sorted(industry_avgs)[len(industry_avgs) // 2]

        for symbol, df in bars.items():
            ind = self._indicators(df)
            last = ind.iloc[-1]
            idx = len(ind) - 1
            vs = ind["volume"]
            vma = ind["vol_ma20"].iloc[idx]

            if strong:
                # ── 强势方向分支 ──
                if idx < 20:
                    continue
                if last["close"] / ind.iloc[idx - 20]["close"] - 1 <= 0:
                    continue  # 近 20 日需上涨
                vol5 = vs.iloc[idx - 4:idx + 1].mean()
                if vs.iloc[idx] < vol5:
                    continue  # 当日量 ≥ 5日均量
                if last["close"] / last["open"] - 1 < -0.02:
                    continue  # 非大阴线
                industry = self._industry_map.get(symbol, "")
                if industry and sector_median is not None:
                    st = self._sector_strength(industry, rets)
                    if st is not None and st < sector_median:
                        continue  # 板块强度 ≥ 中位
                score = max(10.0, min(100.0, rets[symbol] * 200))
            else:
                # ── 超卖信号分支 ──
                if not (last["j"] < self._J_THRESHOLD):
                    continue
                if idx < self._CONSEC_DAYS + 1:
                    continue
                if not self._shrink_ok(vs, idx):
                    continue  # 连续 N 日量递减
                if not (vs.iloc[idx] < vma * self._VOL_MA_RATIO):
                    continue
                if idx >= 5 and vs.iloc[idx - 5:idx].max() > vma * self._VOL_SPIKE:
                    continue  # 近 5 日放量日排除
                if idx >= 60:
                    hi60 = ind.iloc[idx - 59:idx + 1]["high"].max()
                    if last["close"] >= hi60 * (1 - self._DEEP_DD):
                        continue  # 深跌过滤
                # 前高后首个 B1 跳过（与回测一致）
                if self._should_skip_b1(ind, idx):
                    continue
                # 分数：距近 3M/6M 最低收盘价；贴 3M 低点时是新底（底→高→回落），
                # 忽略半年前的老底，否则刚创新低的深跌票会被老底误判成 0 分
                low3 = ind["close"].iloc[max(0, idx - 59): idx + 1].min()
                low6 = ind["close"].iloc[max(0, idx - 119): idx + 1].min()
                pct3 = (last["close"] / low3 - 1) * 100 if low3 > 0 else 100
                base = low3 if pct3 <= self._SCORE_FRESH_PCT else min(low3, low6)
                pct = (last["close"] / base - 1) * 100 if base > 0 else 100
                score = max(0, 100 - pct * 2)

            if score <= 0:
                continue
            rows.append({"symbol": symbol, "score": score})

        if not rows:
            logger.info("ZGeV7Strategy 选出 0 只股票")
            return []

        # ST 排除
        names = get_stock_names([r["symbol"] for r in rows])
        rows = [r for r in rows if "ST" not in names.get(r["symbol"], "").upper()]

        rows.sort(key=lambda r: (-r["score"], self._market_cap.get(r["symbol"], 0)))
        selected = [r["symbol"] for r in rows[: self._STRONG_CAP]]
        logger.info(f"ZGeV7Strategy 选出 {len(selected)} 只股票")
        for r in rows[: self._STRONG_CAP]:
            logger.info(f"  ★ {r['symbol']} {names.get(r['symbol'], '')} 分数{r['score']:.1f}")
        return selected
