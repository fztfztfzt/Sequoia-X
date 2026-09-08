"""回测通用数据层：baostock 重试包装、磁盘缓存、交易日历、指数均线。

与具体策略无关，任何回测脚本都从这里取数，保证口径一致。
"""

import json
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

import pandas as pd

DB_PATH = "data/sequoia_v2.db"
CACHE_DIR = "data/cache"


def _bs_retry_fetch(fetch: Callable[[], list], n_attempts: int = 5, min_rows: int = 1) -> list:
    """baostock 查询重试包装：网络超时/异常时重试，直到拿到 ≥min_rows 行或耗尽次数。

    baostock 高峰期（收盘后）经常超时且 rs 静默返回空数据，必须重试+校验行数，
    否则回测输入残缺导致结果随机漂移。
    """
    last_err: Exception | None = None
    for i in range(n_attempts):
        try:
            rows = fetch()
            if len(rows) >= min_rows:
                return rows
            last_err = RuntimeError(f"返回 {len(rows)} 行 < 期望 {min_rows}")
        except Exception as exc:
            last_err = exc
        time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"baostock 重试 {n_attempts} 次仍失败: {last_err}")


def _disk_cache(key: str) -> dict | None:
    p = Path(CACHE_DIR) / f"{key}.json"
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def _disk_cache_save(key: str, obj: dict) -> None:
    Path(CACHE_DIR).mkdir(exist_ok=True)
    with open(Path(CACHE_DIR) / f"{key}.json", "w", encoding="utf-8") as f:
        json.dump(obj, f)


def load_trade_dates(start: str, end: str, db_path: str = DB_PATH) -> list[str]:
    """本地库交易日历（[start, end] 闭区间，升序）。"""
    import sqlite3

    with sqlite3.connect(db_path) as conn:
        rows = conn.execute(
            "SELECT DISTINCT date FROM stock_daily WHERE date BETWEEN ? AND ? ORDER BY date",
            (start, end),
        ).fetchall()
    return [r[0] for r in rows]


def load_index_ma(start: str, end: str, window: int = 20) -> dict[str, bool]:
    """拉取沪深300 日线并计算 MA{window}，返回 {date: close > MA{window}}（行情过滤用）。

    带重试与磁盘缓存（key 含 end，当日新数据落地后自动失效）。
    """
    import baostock as bs

    cache_key = f"index_ma_{start}_{end}_{window}"
    cached = _disk_cache(cache_key)
    if cached is not None:
        return {d: v for d, v in cached.items()}

    pre = (date.fromisoformat(start) - timedelta(days=window + 30)).strftime("%Y-%m-%d")

    def _fetch() -> list:
        lg = bs.login()
        if lg.error_code != "0":
            raise RuntimeError(f"baostock 登录失败: {lg.error_msg}")
        try:
            rs = bs.query_history_k_data_plus(
                "sh.000300", "date,close", start_date=pre, end_date=end,
                frequency="d", adjustflag="3",
            )
            rows = []
            while rs.next():
                d, c = rs.get_row_data()[:2]
                if c:
                    rows.append((d, float(c)))
            return rows
        finally:
            bs.logout()

    rows = _bs_retry_fetch(_fetch, min_rows=window + 5)
    df = pd.DataFrame(rows, columns=["date", "close"])
    col = f"ma{window}"
    df[col] = df["close"].rolling(window).mean()
    out = {r.date: bool(r.close > getattr(r, col)) for r in df.itertuples()}
    _disk_cache_save(cache_key, out)
    return out
