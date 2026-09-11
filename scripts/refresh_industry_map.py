"""刷新行业映射 data/industry_map.json（生产与回测共用的唯一来源）。

数据源：baostock query_stock_industry（全市场），落盘为 {symbol: 行业}。
生产（zge_v7 强势方向板块过滤）与回测（_get_industries）都以此文件为准。

运行：python refresh_industry_map.py        # 全市场刷新
     python refresh_industry_map.py --watchlist-only  # 仅自选池（快）
"""

import io
import json
import socket
import sys
import time

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
socket.setdefaulttimeout(20.0)

OUT = "data/industry_map.json"


def fetch_industries(n_attempts: int = 5) -> dict[str, str]:
    """拉取 baostock 全市场行业映射 {symbol(6位): 行业}，带重试。"""
    import baostock as bs

    last_err: Exception | None = None
    for i in range(n_attempts):
        try:
            lg = bs.login()
            if lg.error_code != "0":
                raise RuntimeError(f"baostock 登录失败: {lg.error_msg}")
            try:
                rs = bs.query_stock_industry()
                rows = []
                while rs.next():
                    row = rs.get_row_data()  # [updateDate, code, code_name, industry, ...]
                    if len(row) >= 4 and row[1]:
                        rows.append((row[1].split(".")[-1], row[3]))
                if not rows:
                    raise RuntimeError(f"返回 {len(rows)} 行")
                return dict(rows)
            finally:
                bs.logout()
        except Exception as exc:
            last_err = exc
            print(f"[warn] 第 {i + 1} 次拉取失败: {exc}，重试...")
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"baostock 重试 {n_attempts} 次仍失败: {last_err}")


def main() -> None:
    watchlist_only = "--watchlist-only" in sys.argv
    wl = set()
    if watchlist_only:
        import re
        try:
            with open("data/watchlist.txt", encoding="utf-8") as f:
                for line in f:
                    m = re.match(r"(SH|SZ)(\d{6})", line.strip())
                    if m:
                        wl.add(m.group(2))
        except FileNotFoundError:
            print("watchlist.txt 不存在，改为全市场刷新")
            watchlist_only = False

    mapping = fetch_industries()
    if watchlist_only:
        mapping = {k: v for k, v in mapping.items() if k in wl}

    # 保留旧文件中有而本次未覆盖的条目（如退市股），避免生产丢行业
    try:
        with open(OUT, encoding="utf-8") as f:
            old = json.load(f)
        for k, v in old.items():
            mapping.setdefault(k, v)
    except FileNotFoundError:
        pass

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=1, sort_keys=True)
    print(f"已写入 {OUT}：{len(mapping)} 条（本次刷新覆盖 {len(set(mapping))}）")


if __name__ == "__main__":
    main()
