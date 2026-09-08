"""回测结果记录：每次 run() 自动追加到 markdown 文档 + JSONL 明细。

- data/backtest_records.md   人类可读的回测台账
- data/backtest_records.jsonl 机器可读明细（一行一条，便于后续程序分析）
"""

import json
from datetime import datetime
from pathlib import Path

MD_PATH = "data/backtest_records.md"
JSONL_PATH = "data/backtest_records.jsonl"

# 记录进台账的配置项（Backtester 的关键开关快照）
_CONFIG_KEYS = [
    "start", "end", "init_cash",
    "j_consec_buy", "j_consec_days", "j_consec_vol_ma", "j_consec_loose",
    "buy_filter", "buy_filter_dd", "buy_filter_dd_win",
    "buy_filter_dd_peak", "buy_filter_dd_peak_j50",
    "vol_spike_ma", "index_filter", "index_max_ret", "index_strong_buy",
    "strong_j_max", "strong_ret20_max",
    "skip_first_b1_after_high",
    "weak_max_total_positions", "weak_from_date",
    "disable_stop_loss", "disable_time_stop", "disable_trailing", "disable_long_shadow",
    "partial_profit", "partial_sell_fraction", "reduce_half_full_days",
    "monthly_profit_clear", "monthly_clear_day",
    "max_positions", "max_total_positions",
    "max_daily_buy_ratio", "max_daily_buy_ratio_weak", "min_buy_ratio", "weak_min_buy_ratio",
]


def snapshot_config(bt) -> dict:
    """提取 Backtester 的关键配置快照（外加模块级评分模式）。"""
    cfg = {k: getattr(bt, k, None) for k in _CONFIG_KEYS}
    try:
        import backtest_zge
        cfg["score_base_mode"] = getattr(backtest_zge, "SCORE_BASE_MODE", None)
    except Exception:
        cfg["score_base_mode"] = None
    return cfg


def record_backtest(label: str, bt, summary: dict, notes: str = "") -> None:
    """把一次回测追加记录到台账。label 为实验/策略名，summary 来自 metrics.summarize。"""
    cfg = snapshot_config(bt)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rec = {
        "ts": ts, "label": label, "notes": notes,
        "ret": round(summary["ret"] * 100, 2), "mdd": round(summary["mdd"], 2),
        "final": round(summary["final"], 0), "n": summary["n"],
        "wr": round(summary["wr"], 1), "monthly": summary["monthly"],
        "reasons": summary["reasons"], "config": cfg,
    }
    # JSONL 明细
    p = Path(JSONL_PATH)
    p.parent.mkdir(exist_ok=True)
    with open(p, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    # Markdown 台账
    if not Path(MD_PATH).exists():
        with open(MD_PATH, "w", encoding="utf-8") as f:
            f.write(
                "# 回测结果台账\n\n"
                "每次 `Backtester.run()` 自动追加一条。参数详情见同行 JSONL 记录。\n\n"
                "| 时间 | 名称 | 窗口 | 总收益 | 最大回撤 | 笔数 | 胜率 | 备注 |\n"
                "|---|---|---|---|---|---|---|---|\n"
            )
    with open(MD_PATH, "a", encoding="utf-8") as f:
        window = f"{cfg.get('start')} ~ {cfg.get('end')}"
        f.write(
            f"| {ts} | {label} | {window} | {rec['ret']:+.2f}% | {rec['mdd']:.2f}% "
            f"| {rec['n']} | {rec['wr']:.1f}% | {notes} |\n"
        )
