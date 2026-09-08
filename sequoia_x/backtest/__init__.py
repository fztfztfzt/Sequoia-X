"""Sequoia-X 通用回测框架。

分层：
- datasource.py  数据获取（baostock 重试/磁盘缓存、交易日历、指数均线）
- metrics.py     结果指标（收益/回撤/胜率/月度分布）
- records.py     回测结果记录（markdown 文档 + JSONL 明细）
- presets.py     策略配置预设（各策略/变体的统一入口）

策略专属实现（如 ZGe 的 Backtester）放在仓库根目录的独立脚本中：
- backtest_zge.py          ZGe 策略回测引擎 + 实验开关
- backtest_simple.py       ZGe V7 定档配置
- backtest_ablation.py 等  实验脚本
"""

from sequoia_x.backtest.datasource import (  # noqa: F401
    DB_PATH,
    _bs_retry_fetch,
    _disk_cache,
    _disk_cache_save,
    load_index_ma,
    load_trade_dates,
)
from sequoia_x.backtest.metrics import summarize  # noqa: F401
from sequoia_x.backtest.records import record_backtest  # noqa: F401
