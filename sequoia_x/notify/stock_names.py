"""股票名称查询模块：腾讯行情接口批量查询（带缓存）。"""

from functools import lru_cache

import requests


@lru_cache(maxsize=4096)
def _fetch_names(codes_csv: str) -> tuple[tuple[str, str], ...]:
    """腾讯行情接口批量查询名称，返回 ((code, name), ...)，失败返回空。"""
    query = ",".join(
        ("sh" if c.startswith(("6", "9")) else "sz") + c for c in codes_csv.split(",")
    )
    try:
        resp = requests.get(f"https://qt.gtimg.cn/q={query}", timeout=5)
        resp.encoding = "gbk"
        pairs = []
        for line in resp.text.strip().split(";"):
            fields = line.split("~")
            if len(fields) > 2 and fields[1]:
                pairs.append((fields[2], fields[1]))
        return tuple(pairs)
    except Exception:
        return ()


def get_stock_names(symbols: list[str]) -> dict[str, str]:
    """返回 {code: name}，查不到的代码原样返回。"""
    mapping = dict(_fetch_names(",".join(symbols)))
    return {s: mapping.get(s, s) for s in symbols}
