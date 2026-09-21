# -*- coding: utf-8 -*-
"""自选股国庆节前后15个交易日表现分析（2021-2025）——健壮版。

改进：socket 超时防 baostock 卡死、逐股增量落盘、进度日志、定期重连、失败重试。
口径：
- T0 = 当年9月最后一个交易日（节前最后收盘）
- pre15: T0-15 收盘 -> T0 收盘；first/post5/post15: T0 后第 1/5/15 交易日相对 T0
- mdd: T0 起 15 个交易日内收盘峰谷最大回撤
数据：baostock 后复权 adjustflag=1。当前自选池，含幸存者偏差。
"""
import socket
import sys
import time

import baostock as bs
import pandas as pd

WATCHLIST = "data/watchlist.txt"
OUT_DETAIL = "data/cache/post_holiday_watchlist_detail.csv"
OUT_LOG = "data/cache/post_holiday_pull.log"
YEARS = range(2021, 2026)


def log(msg):
    with open(OUT_LOG, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%H:%M:%S')} {msg}\n")


def load_watchlist_a_stocks():
    codes = []
    with open(WATCHLIST, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            parts = line.split("\t")
            sym, name = parts[0], parts[1]
            if not (sym.startswith("SH") or sym.startswith("SZ")):
                continue
            num = sym[2:]
            if num.startswith(("60", "68", "00", "30")):
                codes.append((f"{sym[:2].lower()}.{num}", name))
    return codes


def login():
    lg = bs.login()
    if lg.error_code != "0":
        raise RuntimeError(f"login failed: {lg.error_msg}")


def pull_stock(code):
    rs = bs.query_history_k_data_plus(
        code, "date,close", start_date="2021-08-01", end_date="2025-12-31",
        frequency="d", adjustflag="1")
    rows = []
    while rs.error_code == "0" and rs.next():
        rows.append(rs.get_row_data())
    if rs.error_code != "0":
        raise RuntimeError(f"query error {rs.error_code}: {rs.error_msg}")
    if not rows:
        return None
    df = pd.DataFrame(rows, columns=["date", "close"])
    df["date"] = pd.to_datetime(df["date"])
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    return df.dropna().sort_values("date").reset_index(drop=True)


def year_windows(df, y):
    d = df[df["date"].dt.year == y]
    sep = d[d["date"].dt.month == 9]
    if sep.empty:
        return None
    d = d.reset_index(drop=True)
    pos = d.index[d["date"] == sep.iloc[-1]["date"]][0]
    if pos < 15 or len(d) - pos < 16:
        return None
    t0_close = d.iloc[pos]["close"]
    closes = d["close"].tolist()
    post = closes[pos + 1: pos + 16]
    pre = closes[pos - 15: pos + 1]
    peak, mdd = t0_close, 0.0
    for c in post:
        peak = max(peak, c)
        mdd = min(mdd, c / peak - 1)
    return dict(
        pre15=(t0_close / pre[0] - 1) * 100,
        first=(post[0] / t0_close - 1) * 100,
        post5=(post[4] / t0_close - 1) * 100,
        post15=(post[14] / t0_close - 1) * 100,
        mdd=mdd * 100,
    )


def main():
    socket.setdefaulttimeout(30)
    stocks = load_watchlist_a_stocks()
    log(f"start, {len(stocks)} stocks")
    print(f"自选池 A 股：{len(stocks)} 只", flush=True)
    login()
    rows_buf = []
    fail = []
    for i, (code, name) in enumerate(stocks, 1):
        got = False
        for attempt in (1, 2):
            try:
                df = pull_stock(code)
                if df is not None and not df.empty:
                    for y in YEARS:
                        r = year_windows(df, y)
                        if r:
                            rows_buf.append(dict(year=y, code=code, name=name, **r))
                got = True
                break
            except Exception as e:
                log(f"[RETRY{attempt}] {code} {name}: {e}")
                time.sleep(2)
                try:
                    bs.logout()
                except Exception:
                    pass
                login()
        if not got:
            fail.append((code, name))
            log(f"[FAIL] {code} {name}")
        if i % 10 == 0:
            log(f"progress {i}/{len(stocks)}")
            # 增量落盘，防中途挂掉全丢
            pd.DataFrame(rows_buf).to_csv(OUT_DETAIL, index=False, encoding="utf-8-sig")
        if i % 40 == 0:
            try:
                bs.logout()
            except Exception:
                pass
            login()
    try:
        bs.logout()
    except Exception:
        pass
    d = pd.DataFrame(rows_buf)
    d.to_csv(OUT_DETAIL, index=False, encoding="utf-8-sig")
    log(f"done, {len(stocks)} stocks, {len(d)} rows, fail={fail}")
    print(f"\n拉取失败：{fail}")
    print(f"明细行数：{len(d)}（存 {OUT_DETAIL}）\n")

    agg = d.groupby("year").agg(
        只数=("code", "nunique"),
        节前15日中位=("pre15", "median"),
        首日中位=("first", "median"),
        首日上涨占比=("first", lambda s: (s > 0).mean() * 100),
        节后5日中位=("post5", "median"),
        节后15日中位=("post15", "median"),
        节后15日均值=("post15", "mean"),
        节后15日上涨占比=("post15", lambda s: (s > 0).mean() * 100),
        回撤中位=("mdd", "median"),
        回撤超5Pct占比=("mdd", lambda s: (s < -5).mean() * 100),
        回撤超10Pct占比=("mdd", lambda s: (s < -10).mean() * 100),
    ).round(2)
    print("=== 自选股历年国庆窗口汇总（%） ===")
    print(agg.to_string(), flush=True)
    with open("data/cache/post_holiday_summary.txt", "w", encoding="utf-8") as f:
        f.write(agg.to_string())


if __name__ == "__main__":
    sys.exit(main())
