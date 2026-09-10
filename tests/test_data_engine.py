"""数据引擎属性测试。"""

import sqlite3
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from hypothesis import given, settings as h_settings
from hypothesis import strategies as st

from sequoia_x.core.config import Settings
from sequoia_x.data.engine import DataEngine


def make_engine_in(tmp_dir: str) -> tuple[DataEngine, Settings]:
    """创建使用临时数据库的 DataEngine 实例。"""
    settings = Settings(
        db_path=str(Path(tmp_dir) / "test.db"),
        start_date="2024-01-01",
        feishu_webhook_url="https://example.com/hook",
    )
    engine = DataEngine(settings)
    return engine, settings


# Property 4: (symbol, date) 唯一约束防止重复写入
@given(
    symbol=st.text(min_size=6, max_size=6, alphabet="0123456789"),
    trade_date=st.dates(min_value=date(2024, 1, 1), max_value=date(2025, 12, 31)),
)
@h_settings(max_examples=50, deadline=None)
def test_unique_symbol_date_constraint(symbol: str, trade_date: date) -> None:
    """相同 (symbol, date) 插入两次，数据库中该组合记录数应保持为 1。"""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        engine, _ = make_engine_in(tmp_dir)
        row = {
            "symbol": symbol, "date": str(trade_date),
            "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5,
            "volume": 1000.0, "turnover": 10500.0,
        }
        df = pd.DataFrame([row])
        with sqlite3.connect(engine.db_path) as conn:
            df.to_sql("stock_daily", conn, if_exists="append", index=False, method="multi")
            try:
                df.to_sql("stock_daily", conn, if_exists="append", index=False, method="multi")
            except sqlite3.IntegrityError:
                pass
            count = conn.execute(
                "SELECT COUNT(*) FROM stock_daily WHERE symbol=? AND date=?",
                (symbol, str(trade_date)),
            ).fetchone()[0]
        assert count == 1


def test_sync_today_bulk_preserves_other_symbols_on_same_date() -> None:
    """增量写入一只股票时，不应删除同交易日其他股票的数据。"""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        engine, _ = make_engine_in(tmp_dir)
        rows = [
            ("000001", "2026-09-07", 10.0, 10.0, 10.0, 10.0, 1000.0, 10000.0),
            ("000002", "2026-09-08", 20.0, 20.0, 20.0, 20.0, 2000.0, 40000.0),
        ]
        with sqlite3.connect(engine.db_path) as conn:
            conn.executemany(
                "INSERT INTO stock_daily "
                "(symbol, date, open, high, low, close, volume, turnover) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )

        fetched = [["000001", "2026-09-08", "11", "11", "11", "11", "1100", "12100"]]
        with patch.object(engine, "_get_last_trade_date", return_value="2026-09-08"), \
             patch("sequoia_x.data.engine._bs_fetch_batch", return_value=(fetched, 0)):
            assert engine.sync_today_bulk(only_symbols={"000001", "000002"}) == 1

        with sqlite3.connect(engine.db_path) as conn:
            actual = conn.execute(
                "SELECT symbol, close FROM stock_daily WHERE date = ? ORDER BY symbol",
                ("2026-09-08",),
            ).fetchall()
        assert actual == [("000001", 11.0), ("000002", 20.0)]
