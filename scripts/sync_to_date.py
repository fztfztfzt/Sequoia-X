"""补齐到指定交易日的全市场增量数据（绕过盘中保护）。

用法：python scripts/sync_to_date.py YYYY-MM-DD

仅允许传「已完结」的交易日（非当日盘中）：当日盘中直接跑 main.py --full-sync
会把未收盘的半根 K 线写进库，main.py 有 _is_trading_session 保护；本脚本用于
盘中补历史日（如昨日漏拉），把增量终点钉在指定日期上，直接调引擎、不跑策略不推送。
"""

import io
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from datetime import date  # noqa: E402

from sequoia_x.core.config import get_settings  # noqa: E402
from sequoia_x.data import engine as eng_mod  # noqa: E402
from sequoia_x.data.engine import DataEngine  # noqa: E402


def main() -> None:
    if len(sys.argv) < 2:
        print("用法：python scripts/sync_to_date.py YYYY-MM-DD")
        sys.exit(1)
    target = sys.argv[1]
    try:
        date.fromisoformat(target)
    except ValueError:
        print(f"日期格式非法：{target}")
        sys.exit(1)
    if target >= date.today().strftime("%Y-%m-%d"):
        print(f"拒绝：{target} 不是已完结的历史日（当日请收盘后用 main.py --full-sync）")
        sys.exit(1)

    # 钉死增量终点，绕过盘中把「今天」当终点的行为
    DataEngine._get_last_trade_date = lambda self, days_back=30: target
    eng_mod.logger.info(f"sync_to_date：全市场增量终点 = {target}")
    engine = DataEngine(get_settings())
    count = engine.sync_today_bulk()
    eng_mod.logger.info(f"sync_to_date 完成，写入 {count} 条")


if __name__ == "__main__":
    main()
