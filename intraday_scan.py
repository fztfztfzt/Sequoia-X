"""盘中预扫描：14:50 拉实时快照，拼接「今日准K线」重算信号，输出收盘大概率触发的票。

用法：python intraday_scan.py [--date YYYY-MM-DD]
口径（与回测 T 日收盘成交对齐）：
  - J 值/20日均量/60日高/3M低点：历史日线(截止昨日) + 今日准K线（现价、累计量×时间折算）
  - 缩量判定：今日预估全天量 = 14:50 累计量 / 已交易分钟占比
  - 强市判定：沪深300 现价 vs 昨收的近20日涨幅（近似）
输出：今日预计触发信号 Top10（代码/名称/J/预估量比/回撤/评分）
"""

import io
import json
import re
import socket
import sys
import urllib.request
from datetime import datetime

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
socket.setdefaulttimeout(20.0)

from dotenv import load_dotenv

load_dotenv()

import pandas as pd

from sequoia_x.backtest.datasource import load_trade_dates
from sequoia_x.core.config import get_settings
from sequoia_x.data.engine import DataEngine
from sequoia_x.strategy.zge_v7 import ZGeV7Strategy

# 交易时段（分钟）：09:30-11:30, 13:00-15:00
SESSIONS = [(9 * 60 + 30, 11 * 60 + 30), (13 * 60, 15 * 60)]
SCAN_RATIO_MIN = 0.85  # 至少走完 85% 交易时间才扫描（14:47 后）


def traded_minutes(now: datetime) -> int:
    """今日已交易分钟数（截至 now）。"""
    cur = now.hour * 60 + now.minute
    total = 0
    for s, e in SESSIONS:
        total += max(0, min(cur, e) - s)
    return total


def fetch_tencent_quotes(codes: list[str]) -> dict[str, dict]:
    """腾讯行情接口批量拉实时快照。codes: ['sz000725', ...]

    返回价格为真实价（未复权），与库内后复权价不同——拼接前需按复权因子换算。
    """
    out = {}
    url = "https://qt.gtimg.cn/q=" + ",".join(codes)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    data = urllib.request.urlopen(req, timeout=15).read().decode("gbk")
    for line in data.strip().split(";"):
        if "~" not in line:
            continue
        f = line.split("~")
        # f[2]=代码 f[3]=现价 f[4]=昨收 f[5]=今开 f[6]=成交量(手) f[33]=最高 f[34]=最低
        try:
            out[f[2]] = {
                "price": float(f[3]),
                "prev_close": float(f[4]),
                "open": float(f[5]),
                "volume": float(f[6]) * 100,  # 手→股
                "high": float(f[33]),
                "low": float(f[34]),
            }
        except (ValueError, IndexError):
            continue
    return out


def main() -> None:
    now = datetime.now()
    ratio = traded_minutes(now) / 240.0
    if ratio < SCAN_RATIO_MIN:
        print(f"[提示] 当前已交易 {ratio*100:.0f}%，建议 14:47 后运行（结果偏差更小）。仍继续。\n")

    engine = DataEngine(get_settings())
    s = ZGeV7Strategy(engine, get_settings())
    wl = s._load_watchlist()
    symbols = [x for x in engine.get_local_symbols() if x in wl]

    # 映射 baostock 代码 → 腾讯代码
    tencent_codes = [("sh" if sym.startswith(("6", "9")) else "sz") + sym for sym in symbols]
    quotes = {}
    # 分批拉（每批 60 只）
    for i in range(0, len(tencent_codes), 60):
        quotes.update(fetch_tencent_quotes(tencent_codes[i:i + 60]))
    # 沪深300 现价（强市判定）
    idx_quotes = fetch_tencent_quotes(["sh000300"])
    hs300_now = idx_quotes.get("000300", {}).get("price")

    print(f"=== 盘中预扫描 {now.strftime('%H:%M')}（时间折算系数 {1/ratio:.3f}） ===\n")

    # 强市判定：沪深300 现价相对 20 个交易日前（近似，用现价/昨收序列外推精度足够）
    r20 = s._hs300_ret20()  # 用昨日收盘口径
    # 用今日涨幅修正
    if hs300_now and r20 is not None:
        hs300 = pd.Series(s._hs300).sort_index()
        yesterday = hs300.iloc[-1]
        r20_adj = (hs300_now / yesterday) * (1 + r20) - 1 if r20 else None
    else:
        r20_adj = r20
    strong = r20_adj is not None and r20_adj >= s._INDEX_MAX_RET
    print(f"沪深300 近20日涨幅（含今日盘中）: {r20_adj*100 if r20_adj else 0:+.1f}% → "
          f"{'强市·强势方向' if strong else '弱市·超卖信号'}\n")

    rows = []
    for sym in symbols:
        q = quotes.get(sym)
        if not q or q["price"] <= 0 or q["volume"] <= 0:
            continue
        try:
            df = engine.get_ohlcv(sym)
        except Exception:
            continue
        if len(df) < s._MIN_BARS:
            continue
        # 复权因子换算：库内为后复权价，腾讯快照为真实价
        try:
            factor = float(df["close"].iloc[-1]) / q["prev_close"]
        except (ZeroDivisionError, KeyError):
            continue
        # 拼接今日准K线（换算到后复权口径，与历史数据一致）
        est_volume = q["volume"] / ratio  # 预估全天量
        today_row = {
            "date": now.strftime("%Y-%m-%d"),
            "open": q["open"] * factor,
            "high": max(q["high"], q["price"]) * factor,
            "low": min(q["low"], q["price"]) * factor,
            "close": q["price"] * factor,
            "volume": est_volume,
        }
        df2 = pd.concat([df, pd.DataFrame([today_row])], ignore_index=True)
        ind = s._indicators(df2)
        idx = len(ind) - 1
        last = ind.iloc[-1]
        vs = ind["volume"]
        vma = ind["vol_ma20"].iloc[idx]
        # 条件逐项评估
        j_ok = last["j"] < s._J_THRESHOLD
        consec = all(vs.iloc[idx - k] < vs.iloc[idx - k - 1] for k in range(s._CONSEC_DAYS))
        vol_ok = vs.iloc[idx] < vma * s._VOL_MA_RATIO
        spike_ok = not (idx >= 5 and vs.iloc[idx - 5:idx].max() > vma * s._VOL_SPIKE)
        hi60 = ind.iloc[idx - 59:idx + 1]["high"].max()
        dd = (1 - last["close"] / hi60) * 100
        deep_ok = dd >= s._DEEP_DD * 100
        low3 = ind["close"].iloc[max(0, idx - 59):idx + 1].min()
        low6 = ind["close"].iloc[max(0, idx - 119):idx + 1].min()
        pct3 = (last["close"] / low3 - 1) * 100 if low3 > 0 else 100
        base = low3 if pct3 <= s._SCORE_FRESH_PCT else min(low3, low6)
        pct = (last["close"] / base - 1) * 100 if base > 0 else 100
        score = max(0, 100 - pct * 2)
        n_fail = sum([not j_ok, not consec, not vol_ok, not spike_ok, not deep_ok])
        rows.append({
            "sym": sym, "j": last["j"], "dd": dd, "vol_ratio": vs.iloc[idx] / (vs.iloc[idx - 1] or 1),
            "est_ratio": est_volume / vs.iloc[idx - 1] if vs.iloc[idx - 1] else 0,
            "score": score, "n_fail": n_fail,
            "fails": [name for name, ok in [
                ("J", j_ok), ("缩量", consec), ("<均量", vol_ok), ("无放量", spike_ok), ("深跌", deep_ok)
            ] if not ok],
        })

    # 全部通过 = 今日收盘大概率触发
    hits = [r for r in rows if r["n_fail"] == 0 and r["score"] > 0]
    hits.sort(key=lambda x: -x["score"])
    print(f"★ 预计今日触发（全条件通过，{len(hits)} 只）:")
    for r in hits[:10]:
        print(f"  {r['sym']}  J={r['j']:6.1f}  回撤={r['dd']:5.1f}%  预估量/昨={r['est_ratio']:.2f}  评分={r['score']:.0f}")
    if not hits:
        print("  （无）")
    print("\n差一条条件的观察票（今日收盘若量价不变即触发）:")
    near = [r for r in rows if r["n_fail"] == 1 and r["score"] > 0]
    near.sort(key=lambda x: -x["score"])
    for r in near[:8]:
        print(f"  {r['sym']}  J={r['j']:6.1f}  回撤={r['dd']:5.1f}%  差: {','.join(r['fails'])}  评分={r['score']:.0f}")
    if not near:
        print("  （无）")


if __name__ == "__main__":
    main()
