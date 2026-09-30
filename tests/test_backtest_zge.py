from types import MethodType

import pandas as pd
import pytest

import backtest_zge
from backtest_zge import Backtester


def _make_backtester(dates: list[str], symbols: tuple[str, ...] = ("000001",)) -> Backtester:
    ind = pd.DataFrame({
        "date": dates,
        "open": [10.0] * len(dates),
        "high": [10.0] * len(dates),
        "low": [10.0] * len(dates),
        "close": [10.0] * len(dates),
        "j": [10.0] * len(dates),
    })
    bt = Backtester.__new__(Backtester)
    bt.start, bt.end = dates[0], dates[-1]
    bt.init_cash = 100_000.0
    bt.ind_map = {symbol: ind.copy() for symbol in symbols}
    bt.names = {}
    bt.industries = {}
    bt.factor_cache = {symbol: 1.0 for symbol in symbols}
    bt._pending_orders = []
    bt.no_buy_dates = set()
    bt.holiday_clear_dates = set()
    bt.market_ok = {}
    bt.monthly_clear_day = 0
    bt.hold_through_holiday = False
    bt.skip_first_b1_after_high = False
    bt.clear_strong_on_weak = False
    bt.monthly_profit_clear = False
    bt.holiday_clear_allow_buy = False
    bt.reduce_half_full_days = 0
    bt.index_filter = 0
    bt.index_max_ret = 0.02
    bt.index_ret5_filter = False
    bt.weak_from_date = None
    bt.index_strong_buy = False
    bt.max_positions = 0
    bt.max_total_positions = 0
    bt.weak_max_total_positions = 0
    bt.min_buy_ratio = 0.0
    bt.weak_min_buy_ratio = 0.0
    bt.max_daily_buy_ratio = 0.0
    bt.max_daily_buy_ratio_weak = 0.0
    bt.exec_price = "open_next"
    bt.open_gap_max = 0.0
    bt.buy_filter = 0
    bt.sector_filter = False
    bt.judge_out = None
    bt.record_label = "test"
    bt.record_notes = ""
    return bt


@pytest.mark.parametrize("blocked_by", ["buy_filter", "sector_filter"])
def test_open_next_applies_buy_filters_before_queuing(monkeypatch, blocked_by: str) -> None:
    dates = pd.date_range("2024-01-01", periods=9, freq="D").strftime("%Y-%m-%d").tolist()
    signal_date = dates[-1]
    ind = pd.DataFrame({
        "date": dates,
        "open": [10.0] * 9,
        "high": [10.0] * 9,
        "low": [10.0, 10.0, 10.0, 10.0, 10.0, 9.0, 8.0, 7.0, 8.0],
        "close": [10.0] * 9,
        "j": [10.0] * 9,
    })
    bt = Backtester.__new__(Backtester)
    bt.start = signal_date
    bt.end = signal_date
    bt.init_cash = 100_000.0
    bt.ind_map = {"000001": ind}
    bt.names = {}
    bt.industries = {"000001": "weak"}
    bt._pending_orders = []
    bt.no_buy_dates = set()
    bt.holiday_clear_dates = set()
    bt.market_ok = {}
    bt.monthly_clear_day = 0
    bt.hold_through_holiday = False
    bt.skip_first_b1_after_high = False
    bt.clear_strong_on_weak = False
    bt.monthly_profit_clear = False
    bt.reduce_half_full_days = 0
    bt.index_filter = 0
    bt.index_max_ret = 0.02
    bt.index_ret5_filter = False
    bt.weak_from_date = None
    bt.index_strong_buy = False
    bt.max_positions = 0
    bt.max_total_positions = 0
    bt.weak_max_total_positions = 0
    bt.min_buy_ratio = 0.0
    bt.weak_min_buy_ratio = 0.0
    bt.max_daily_buy_ratio = 0.0
    bt.max_daily_buy_ratio_weak = 0.0
    bt.exec_price = "open_next"
    bt.buy_filter = 1 if blocked_by == "buy_filter" else 0
    bt.buy_filter_dd = 0.25
    bt.buy_filter_dd_win = 60
    bt.buy_filter_dd_peak = 0
    bt.buy_filter_dd_peak_j50 = False
    bt.sector_filter = blocked_by == "sector_filter"
    bt.judge_out = None
    bt.record_label = "test"
    bt.record_notes = ""
    bt.select_on = MethodType(
        lambda self, d: [{"symbol": "000001", "score": 100.0, "price": 10.0}],
        bt,
    )
    if blocked_by == "sector_filter":
        bt._sector_strength = MethodType(lambda self, industry, d: -0.1, bt)
        bt._sector_median = MethodType(lambda self, d: 0.0, bt)

    monkeypatch.setattr(backtest_zge, "load_trade_dates", lambda start, end: [signal_date])
    monkeypatch.setattr(backtest_zge, "summarize", lambda nav, trades, cash: {"init_cash": cash})
    monkeypatch.setattr(backtest_zge, "record_backtest", lambda *args, **kwargs: None)

    result = bt.run()

    assert bt._pending_orders == []
    assert result["positions"] == {}


def test_open_next_executes_with_unlimited_ratio_and_shared_cash(monkeypatch) -> None:
    dates = ["2024-01-08", "2024-01-09"]
    bt = _make_backtester(dates, ("000001", "000002"))
    bt.select_on = MethodType(
        lambda self, d: [
            {"symbol": "000001", "score": 50.0, "price": 10.0},
            {"symbol": "000002", "score": 50.0, "price": 10.0},
        ] if d == dates[0] else [],
        bt,
    )

    monkeypatch.setattr(backtest_zge, "load_trade_dates", lambda start, end: dates)
    monkeypatch.setattr(backtest_zge, "summarize", lambda nav, trades, cash: {"init_cash": cash})
    monkeypatch.setattr(backtest_zge, "record_backtest", lambda *args, **kwargs: None)

    result = bt.run()

    assert result["final_cash"] == 0.0
    assert set(result["positions"]) == {"000001", "000002"}
    assert all(position["shares"] == 5_000 for position in result["positions"].values())


@pytest.mark.parametrize("blocked_by", ["cooldown", "market", "monthly_clear"])
def test_open_next_drops_pending_orders_on_blocked_execution_day(monkeypatch, blocked_by: str) -> None:
    dates = ["2024-01-30", "2024-01-31"]
    bt = _make_backtester(dates)
    bt.select_on = MethodType(
        lambda self, d: [{"symbol": "000001", "score": 100.0, "price": 10.0}] if d == dates[0] else [],
        bt,
    )
    if blocked_by == "cooldown":
        bt.no_buy_dates = {dates[1]}
    elif blocked_by == "market":
        bt.index_filter = 1
        bt.market_ok = {dates[0]: True, dates[1]: False}
        bt._hs300_ret20 = MethodType(lambda self, d: None, bt)
    else:
        bt.monthly_profit_clear = True

    monkeypatch.setattr(backtest_zge, "load_trade_dates", lambda start, end: dates)
    monkeypatch.setattr(backtest_zge, "summarize", lambda nav, trades, cash: {"init_cash": cash})
    monkeypatch.setattr(backtest_zge, "record_backtest", lambda *args, **kwargs: None)

    result = bt.run()

    assert bt._pending_orders == []
    assert result["positions"] == {}
    assert result["final_cash"] == bt.init_cash


def test_open_next_respects_position_limit_on_execution_day(monkeypatch) -> None:
    dates = ["2024-01-08", "2024-01-09"]
    bt = _make_backtester(dates, ("000001", "000002"))
    bt.max_total_positions = 1
    bt.select_on = MethodType(
        lambda self, d: [
            {"symbol": "000001", "score": 60.0, "price": 10.0},
            {"symbol": "000002", "score": 40.0, "price": 10.0},
        ] if d == dates[0] else [],
        bt,
    )

    monkeypatch.setattr(backtest_zge, "load_trade_dates", lambda start, end: dates)
    monkeypatch.setattr(backtest_zge, "summarize", lambda nav, trades, cash: {"init_cash": cash})
    monkeypatch.setattr(backtest_zge, "record_backtest", lambda *args, **kwargs: None)

    result = bt.run()

    assert list(result["positions"]) == ["000001"]


def test_open_next_recomputes_weak_position_limit_on_execution_day(monkeypatch) -> None:
    dates = ["2024-01-08", "2024-01-09"]
    bt = _make_backtester(dates, ("000001", "000002"))
    bt.index_filter = 1
    bt.market_ok = {dates[0]: True, dates[1]: True}
    bt.max_total_positions = 0
    bt.weak_max_total_positions = 1
    bt._hs300_ret20 = MethodType(lambda self, d: 0.1 if d == dates[0] else 0.0, bt)
    bt.select_on = MethodType(
        lambda self, d: [
            {"symbol": "000001", "score": 60.0, "price": 10.0},
            {"symbol": "000002", "score": 40.0, "price": 10.0},
        ] if d == dates[0] else [],
        bt,
    )

    monkeypatch.setattr(backtest_zge, "load_trade_dates", lambda start, end: dates)
    monkeypatch.setattr(backtest_zge, "summarize", lambda nav, trades, cash: {"init_cash": cash})
    monkeypatch.setattr(backtest_zge, "record_backtest", lambda *args, **kwargs: None)

    result = bt.run()

    assert list(result["positions"]) == ["000001"]


def test_open_next_drops_strong_order_when_market_turns_weak(monkeypatch) -> None:
    dates = ["2024-01-08", "2024-01-09"]
    bt = _make_backtester(dates)
    bt.index_filter = 1
    bt.market_ok = {dates[0]: True, dates[1]: True}
    bt.clear_strong_on_weak = True
    bt._hs300_ret20 = MethodType(lambda self, d: 0.1 if d == dates[0] else 0.0, bt)
    bt.select_on = MethodType(
        lambda self, d: [{"symbol": "000001", "score": 100.0, "price": 10.0}] if d == dates[0] else [],
        bt,
    )

    monkeypatch.setattr(backtest_zge, "load_trade_dates", lambda start, end: dates)
    monkeypatch.setattr(backtest_zge, "summarize", lambda nav, trades, cash: {"init_cash": cash})
    monkeypatch.setattr(backtest_zge, "record_backtest", lambda *args, **kwargs: None)

    result = bt.run()

    assert result["positions"] == {}
    assert result["final_cash"] == bt.init_cash
