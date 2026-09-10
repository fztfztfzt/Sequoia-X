"""评分基准窗口对比：min(3M,6M)（现行） vs 36f新底 vs 仅3M。

复用 backtest_simple.py 的最终配置，仅切换 backtest_zge.SCORE_BASE_MODE。
同一窗口的指标预计算只做一次，三种模式复用（B1 状态机每次重置）。
运行：python backtest_score_base.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


import io
import sys

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

import backtest_zge
from sequoia_x.backtest.metrics import summarize
from sequoia_x.backtest.presets import make_final_v7

INIT_CASH = 1_000_000.0
START, END = "2026-07-06", "2026-09-04"
LONG_START = "2025-09-01"  # 1 年窗口（长周期稳健性验证）
MODES = [("36", "min(3M,6M)"), ("36f", "36f新底"), ("3", "仅3M")]


def make_bt(start: str, end: str):
    """定档配置的 Backtester（配置统一维护在 sequoia_x/backtest/presets.py）。"""
    return make_final_v7(start, end)


def run_once(bt, mode: str, label: str = "") -> dict:
    backtest_zge.SCORE_BASE_MODE = mode
    bt.record_label = label or f"评分基准/{mode}"
    bt._b1_state = {}  # 重置 B1 状态机，避免上一轮残留
    r = bt.run()
    return summarize(r["nav_curve"], r["trades"], bt.init_cash)


def main() -> None:
    for start, end, tag in [(START, END, "2个月"), (LONG_START, END, "1年")]:
        print(f"\n{'=' * 60}\n窗口：{tag}（{start} ~ {end}）\n{'=' * 60}", flush=True)
        bt = make_bt(start, end)
        print(f"预计算完成：{len(bt.ind_map)} 只\n", flush=True)
        print(f"{'基准':<12}{'总收益':>9}{'回撤':>9}{'笔数':>5}{'胜率':>7}", flush=True)
        detail: dict[str, list] = {}
        for mode, label in MODES:
            r = run_once(bt, mode)
            print(f"{label:<12}{r['ret']*100:>8.2f}%{r['mdd']:>8.2f}%{r['n']:>5}{r['wr']:>6.1f}%", flush=True)
            detail[label] = r["trades"]
        base_set = {(t["symbol"], t["buy_date"]) for t in detail["min(3M,6M)"]}
        f_set = {(t["symbol"], t["buy_date"]) for t in detail["36f新底"]}
        extra = f_set - base_set
        removed = base_set - f_set
        if extra or removed:
            print(f"\n36f vs 现行：新增 {len(extra)} 笔 {sorted(extra)[:15]}", flush=True)
            print(f"           替换掉 {len(removed)} 笔 {sorted(removed)[:15]}", flush=True)


if __name__ == "__main__":
    main()
