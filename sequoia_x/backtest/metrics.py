"""回测结果指标计算：收益、最大回撤、胜率、月度分布、卖出原因。"""

from collections import Counter


def summarize(nav_curve: list[dict], trades: list[dict], init_cash: float) -> dict:
    """从回测输出计算标准指标。

    返回：ret（总收益）、mdd（最大回撤%）、final（期末净值）、n（笔数）、
         wr（胜率%）、reasons（卖出原因分布）、monthly（{月份: 收益%}）、
         nav_curve / trades 原样透传。
    """
    final = nav_curve[-1]["nav"] if nav_curve else init_cash
    ret = final / init_cash - 1
    mdd, peak = 0.0, 0.0
    for n in nav_curve:
        peak = max(peak, n["nav"])
        mdd = min(mdd, (n["nav"] - peak) / peak * 100)
    wins = sum(1 for t in trades if t["pnl"] > 0)
    monthly: dict[str, float] = {}
    for n in nav_curve:
        monthly[n["date"][:7]] = n["nav"]
    monthly_ret: dict[str, float] = {}
    prev = init_cash
    for mo in sorted(monthly):
        monthly_ret[mo] = (monthly[mo] / prev - 1) * 100
        prev = monthly[mo]
    return {
        "ret": ret,
        "mdd": mdd,
        "final": final,
        "n": len(trades),
        "wr": wins / len(trades) * 100 if trades else 0.0,
        "init_cash": init_cash,
        "reasons": dict(Counter(t["reason"] for t in trades)),
        "monthly": monthly_ret,
        "nav_curve": nav_curve,
        "trades": trades,
    }
