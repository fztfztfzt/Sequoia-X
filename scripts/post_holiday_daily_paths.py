# -*- coding: utf-8 -*-
"""节后逐日路径分析：卖点和回撤见底日统计。

产出 data/cache/post_holiday_daily_paths.csv：
year, code, name, t0_close, day1..day15 (相对T0收盘的涨幅%), trough_day, trough_pct
"""
import socket
import time

import baostock as bs
import pandas as pd

YEARS = range(2021, 2026)
OUT = "data/cache/post_holiday_daily_paths.csv"
LOG = "data/cache/post_holiday_paths.log"


def log(m):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%H:%M:%S')} {m}\n")


def load_codes():
    codes = []
    with open("data/watchlist.txt", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            sym, name = line.split("\t")[0], line.split("\t")[1]
            if not (sym.startswith("SH") or sym.startswith("SZ")):
                continue
            num = sym[2:]
            if num.startswith(("60", "68", "00", "30")):
                codes.append((f"{sym[:2].lower()}.{num}", name))
    return codes


def pull(code):
    rs = bs.query_history_k_data_plus(
        code, "date,close", start_date="2021-08-01", end_date="2025-12-31",
        frequency="d", adjustflag="1")
    rows = []
    while rs.error_code == "0" and rs.next():
        rows.append(rs.get_row_data())
    if rs.error_code != "0":
        raise RuntimeError(rs.error_msg)
    if not rows:
        return None
    df = pd.DataFrame(rows, columns=["date", "close"])
    df["date"] = pd.to_datetime(df["date"])
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    return df.dropna().sort_values("date").reset_index(drop=True)


def login():
    lg = bs.login()
    if lg.error_code != "0":
        raise RuntimeError(lg.error_msg)


def main():
    socket.setdefaulttimeout(30)
    codes = load_codes()
    log(f"start {len(codes)}")
    login()
    buf = []
    for i, (code, name) in enumerate(codes, 1):
        for attempt in (1, 2):
            try:
                df = pull(code)
                break
            except Exception as e:
                log(f"[RETRY{attempt}] {code}: {e}")
                time.sleep(2)
                try:
                    bs.logout()
                except Exception:
                    pass
                login()
                df = None
        if df is None or df.empty:
            continue
        for y in YEARS:
            d = df[df["date"].dt.year == y].reset_index(drop=True)
            sep = d[d["date"].dt.month == 9]
            if sep.empty:
                continue
            pos = d.index[d["date"] == sep.iloc[-1]["date"]][0]
            if pos < 15 or len(d) - pos < 16:
                continue
            t0 = d.iloc[pos]["close"]
            post = d.iloc[pos + 1: pos + 16]["close"].tolist()
            rel = [(c / t0 - 1) * 100 for c in post]
            trough_pct = min(rel)
            row = {"year": y, "code": code, "name": name, "trough_day": rel.index(trough_pct) + 1,
                   "trough_pct": round(trough_pct, 2)}
            for k, v in enumerate(rel, 1):
                row[f"day{k}"] = round(v, 2)
            buf.append(row)
        if i % 10 == 0:
            log(f"progress {i}/{len(codes)}")
            pd.DataFrame(buf).to_csv(OUT, index=False, encoding="utf-8-sig")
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
    pd.DataFrame(buf).to_csv(OUT, index=False, encoding="utf-8-sig")
    log(f"done {len(buf)} rows")


if __name__ == "__main__":
    main()
