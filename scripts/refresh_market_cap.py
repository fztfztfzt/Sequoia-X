"""刷新市值缓存：腾讯行情接口批量拉取（流通市值，单位 亿元）。

输出 data/market_cap.json：{ "000001": 2289.87, ... }
用于同分候选按市值降序取前 N（回测引擎 backtest_zge 与生产 zge_v7 共用）。
"""

import json
import re
import socket
import sys
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
socket.setdefaulttimeout(20.0)

OUT = "data/market_cap.json"
BATCH = 60


def load_watchlist_codes() -> set[str]:
    codes = set()
    try:
        with open("data/watchlist.txt", encoding="utf-8") as f:
            for line in f:
                m = re.match(r"(SH|SZ)(\d{6})", line.strip())
                if m:
                    codes.add(m.group(2))
    except FileNotFoundError:
        pass
    return codes


def fetch_market_caps(codes: list[str]) -> dict[str, float]:
    """腾讯批量拉流通市值。codes: 6 位纯数字（与行情库口径一致）。"""
    out: dict[str, float] = {}
    for i in range(0, len(codes), BATCH):
        batch = codes[i:i + BATCH]
        query = ",".join(("sh" if c.startswith(("6", "9")) else "sz") + c for c in batch)
        try:
            req = urllib.request.Request(f"https://qt.gtimg.cn/q={query}", headers={"User-Agent": "Mozilla/5.0"})
            data = urllib.request.urlopen(req, timeout=15).read().decode("gbk")
            for line in data.strip().split(";"):
                f = line.split("~")
                if len(f) > 44 and f[2] and f[44]:
                    out[f[2]] = float(f[44])
        except Exception as exc:
            print(f"批次 {i // BATCH + 1} 失败: {exc}", flush=True)
    return out


def main() -> None:
    import sqlite3

    with sqlite3.connect("data/sequoia_v2.db") as conn:
        local = {r[0] for r in conn.execute("SELECT DISTINCT symbol FROM stock_daily")}
    watch = load_watchlist_codes()
    codes = sorted(local | watch)
    print(f"拉取 {len(codes)} 只（本地 {len(local)} + 自选 {len(watch)}）…", flush=True)
    mcap = fetch_market_caps(codes)
    print(f"成功 {len(mcap)} 只", flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(mcap, f, ensure_ascii=False, sort_keys=True)
    print(f"已写入 {OUT}", flush=True)


if __name__ == "__main__":
    main()
