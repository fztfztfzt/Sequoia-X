"""Sequoia-X V2 主程序入口。

两种运行模式：
  python main.py               # 日常模式：8进程增量补数据 + 跑策略 + 飞书推送（2~3分钟）
  python main.py --backfill    # 回填模式：baostock 拉全市场历史K线（首次/补数据用，约12分钟）
"""

import argparse
import sys
from dotenv import load_dotenv
load_dotenv()

from datetime import date, datetime, time as dtime

import socket
socket.setdefaulttimeout(20.0)

from sequoia_x.core.config import get_settings
from sequoia_x.core.logger import get_logger
from sequoia_x.data.engine import DataEngine
from sequoia_x.notify.feishu import FeishuNotifier
from sequoia_x.strategy.base import BaseStrategy
from sequoia_x.strategy.high_tight_flag import HighTightFlagStrategy
from sequoia_x.strategy.limit_up_shakeout import LimitUpShakeoutStrategy
from sequoia_x.strategy.ma_volume import MaVolumeStrategy
from sequoia_x.strategy.turtle_trade import TurtleTradeStrategy
from sequoia_x.strategy.uptrend_limit_down import UptrendLimitDownStrategy
from sequoia_x.strategy.rps_breakout import RpsBreakoutStrategy
from sequoia_x.strategy.private_placement import PrivatePlacementStrategy
from sequoia_x.strategy.zge import ZGeStrategy
from sequoia_x.strategy.zge_v7 import ZGeV7Strategy


def _is_trading_session(now: datetime | None = None) -> bool:
    """判断当前是否处于 A 股交易时段（工作日 9:30-15:00）。

    盘中当日 K 线未定型，跳过增量拉取可避免盘中数据污染日线库；
    法定节假日按工作日近似处理（当日无成交数据时 sync 自然为空）。
    """
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    return dtime(9, 30) <= now.time() <= dtime(15, 0)


def _load_watchlist_codes(path: str = "data/watchlist.txt") -> set[str]:
    """读取自选股清单，返回 6 位代码集合（与策略 _load_watchlist 同口径）。"""
    import re

    codes = set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                m = re.match(r"(SH|SZ)(\d{6})", line.strip())
                if m:
                    codes.add(m.group(2))
    except FileNotFoundError:
        logger.warning(f"自选股清单不存在：{path}，本次将全市场同步")
        return set()
    return codes


def main() -> None:
    parser = argparse.ArgumentParser(description="Sequoia-X V2 选股系统")
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="回填模式：通过 baostock 拉取全市场历史 K 线（约12分钟）",
    )
    parser.add_argument(
        "--no-sync",
        action="store_true",
        help="跳过数据增量更新，直接用本地数据跑策略",
    )
    parser.add_argument(
        "--full-sync",
        action="store_true",
        help="同步全市场行情（约40分钟）；缺省只同步自选池（约2分钟，策略够用）",
    )
    args = parser.parse_args()

    try:
        # 1. 初始化配置
        settings = get_settings()

        # 2. 初始化日志
        logger = get_logger(__name__)
        logger.info("Sequoia-X V2 启动")

        # 3. 初始化数据引擎
        engine = DataEngine(settings)

        if args.backfill:
            # ── 回填模式：单线程保守拉历史 K 线，自动多轮重跑 ──
            logger.info("进入回填模式...")
            all_symbols = engine.get_all_symbols()
            engine.backfill(all_symbols)
            logger.info("Sequoia-X V2 回填模式运行完成")
            return

        # ── 日常模式：盘中/--no-sync 跳过数据拉取，其余情况增量补数据 + 策略 + 推送 ──
        if args.no_sync or _is_trading_session():
            logger.info("跳过数据拉取，直接执行策略（使用本地数据）")
        else:
            if args.full_sync:
                logger.info("开始拉取全市场快照（约40分钟）...")
                count = engine.sync_today_bulk()
                logger.info(f"快照同步完成，写入 {count} 条数据")
            else:
                # 默认只同步自选池（策略只用这些票，约2分钟）；全市场用 --full-sync
                watch = _load_watchlist_codes()
                logger.info(f"开始拉取自选池快照（{len(watch)} 只，约2分钟；全市场用 --full-sync）...")
                count = engine.sync_today_bulk(only_symbols=watch)
                logger.info(f"自选池同步完成，写入 {count} 条数据")

        # 4. 策略列表（新增策略在此追加即可）
        # ── 旧策略已停用（取消注释即可恢复）──
        # strategies: list[BaseStrategy] = [
        #     MaVolumeStrategy(engine=engine, settings=settings),
        #     TurtleTradeStrategy(engine=engine, settings=settings),
        #     HighTightFlagStrategy(engine=engine, settings=settings),
        #     LimitUpShakeoutStrategy(engine=engine, settings=settings),
        #     UptrendLimitDownStrategy(engine=engine, settings=settings),
        #     RpsBreakoutStrategy(engine=engine, settings=settings),
        #     PrivatePlacementStrategy(engine=engine, settings=settings),
        #     ZGeStrategy(engine=engine, settings=settings),
        # ]
        # ZGe V7 最终版（2026-09-07 定型，与回测引擎一致）
        strategies: list[BaseStrategy] = [
            ZGeV7Strategy(engine=engine, settings=settings),
        ]

        notifier = FeishuNotifier(settings)

        # 5. 遍历策略，有结果则推送至对应机器人
        for strategy in strategies:
            strategy_name = type(strategy).__name__
            logger.info(f"执行策略：{strategy_name}")

            selected: list[str] = strategy.run()
            logger.info(f"{strategy_name} 选出 {len(selected)} 只股票")

            if selected:
                notifier.send(
                    symbols=selected,
                    strategy_name=strategy_name,
                    webhook_key=strategy.webhook_key,
                )
            else:
                logger.info(f"{strategy_name} 无选股结果，跳过推送")

    except Exception:
        try:
            _logger = get_logger(__name__)
            _logger.exception("主流程发生未捕获异常，程序终止")
        except Exception:
            import traceback
            traceback.print_exc()
        sys.exit(1)

    logger.info("Sequoia-X V2 运行完成")


if __name__ == "__main__":
    main()
