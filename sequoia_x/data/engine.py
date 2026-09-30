"""数据引擎模块：负责 SQLite 行情数据存储与 baostock 增量同步。"""

import sqlite3
from pathlib import Path

import pandas as pd

from sequoia_x.core.config import Settings
from sequoia_x.core.logger import get_logger

logger = get_logger(__name__)


_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS stock_daily (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol   TEXT    NOT NULL,
    date     TEXT    NOT NULL,
    open     REAL,
    high     REAL,
    low      REAL,
    close    REAL,
    volume   REAL,
    turnover REAL,
    UNIQUE (symbol, date)
);
"""

_CREATE_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_symbol_date ON stock_daily (symbol, date);
"""


def _bs_fetch_batch(tasks: list) -> tuple[list, int]:
    """顺序批量拉取 baostock 数据（单进程调用，含容错）。

    容错机制（与 backfill 对齐）：
    - 登录失败重试 3 次，间隔递增
    - 单只查询失败重试 3 次，间隔递增（2s/4s/8s）
    - 每 100 只股票自动重连，防止长连接超时
    - 查询前限速 0.5s，降低请求频率防止服务端限流

    返回 (rows, fail_count)。
    """
    import socket
    import time
    from datetime import date

    import baostock as bs

    logger = get_logger(__name__)
    socket.setdefaulttimeout(20.0)
    max_retries = 3
    reconnect_interval = 100
    query_interval = 0.5

    def _login() -> bool:
        for attempt in range(max_retries):
            lg = bs.login()
            if lg.error_code == "0":
                return True
            if attempt < max_retries - 1:
                time.sleep(2 ** (attempt + 1))
        logger.error(f"baostock 登录失败（{max_retries}次重试均失败）")
        return False

    if not _login():
        return [], len(tasks)

    results = []
    fail_count = 0
    since_reconnect = 0
    processed = 0
    _t0 = time.time()

    try:
        for symbol, bs_code, start, end in tasks:
            # 定期重连，防止长连接超时
            since_reconnect += 1
            if since_reconnect >= reconnect_interval:
                bs.logout()
                time.sleep(1)
                if not _login():
                    fail_count += len(tasks) - processed  # 剩余任务全部视为失败
                    return results, fail_count
                since_reconnect = 0

            processed += 1

            if processed % 100 == 0:
                elapsed = time.time() - _t0
                rate = elapsed / processed
                remain = (len(tasks) - processed) * rate
                logger.info(
                    f"进度 {processed}/{len(tasks)}，失败 {fail_count}，"
                    f"已用 {elapsed/60:.1f} 分钟，预计剩余 {remain/60:.1f} 分钟"
                )

            # 限速：每次查询前等待，防止请求过密触发服务端超时
            time.sleep(query_interval)

            query_ok = False
            for attempt in range(max_retries):
                try:
                    rs = bs.query_history_k_data_plus(
                        bs_code,
                        "date,open,high,low,close,volume,amount",
                        start_date=start,
                        end_date=end,
                        frequency="d",
                        adjustflag="1",  # 后复权
                    )
                    if rs.error_code != "0":
                        raise RuntimeError(rs.error_msg)

                    rows = []
                    while rs.next():
                        rows.append([symbol] + rs.get_row_data())

                    # 行数校验：区间跨度大但行数极少 => baostock 长连接降级截断，
                    # 按失败重试（重连后恢复），避免静默写入残缺数据
                    span_days = (date.fromisoformat(end) - date.fromisoformat(start)).days
                    if span_days > 10 and len(rows) <= 2:
                        raise RuntimeError(f"数据疑似截断：区间 {span_days} 天仅返回 {len(rows)} 行")

                    results.extend(rows)
                    query_ok = True
                    break

                except Exception as exc:
                    if attempt < max_retries - 1:
                        wait = 2 ** (attempt + 1)
                        logger.warning(
                            f"[{symbol}] 第{attempt + 1}次失败: {exc}，{wait}s 后重试"
                        )
                        time.sleep(wait)
                        # 重连 baostock
                        bs.logout()
                        time.sleep(1)
                        _login()
                    else:
                        logger.warning(f"[{symbol}] {max_retries}次重试均失败，跳过")

            if not query_ok:
                fail_count += 1

    finally:
        bs.logout()

    return results, fail_count


class DataEngine:
    """行情数据引擎，负责 SQLite 存储和 baostock 数据同步。"""

    def __init__(self, settings: Settings) -> None:
        self.db_path: str = settings.db_path
        self.start_date: str = settings.start_date
        self._init_db()

    def _init_db(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(_CREATE_TABLE_SQL)
            conn.execute(_CREATE_INDEX_SQL)
            conn.commit()
        logger.info(f"数据库初始化完成：{self.db_path}")

    def _get_last_date(self, symbol: str) -> str | None:
        with sqlite3.connect(self.db_path) as conn:
            row = conn.execute(
                "SELECT MAX(date) FROM stock_daily WHERE symbol = ?",
                (symbol,),
            ).fetchone()
        return row[0] if row and row[0] else None

    def get_ohlcv(self, symbol: str) -> pd.DataFrame:
        with sqlite3.connect(self.db_path) as conn:
            df = pd.read_sql(
                "SELECT * FROM stock_daily WHERE symbol = ? ORDER BY date",
                conn,
                params=(symbol,),
            )
        return df

    @staticmethod
    def _to_baostock_code(symbol: str) -> str:
        """将纯数字代码转为 baostock 格式：6/9开头 -> sh，其余 -> sz。"""
        prefix = "sh" if symbol.startswith(("6", "9")) else "sz"
        return f"{prefix}.{symbol}"

    def _get_last_trade_date(self, days_back: int = 30) -> str:
        """通过 baostock 查询最近交易日（近 days_back 天内最后一天 is_trading_day=1）。"""
        import baostock as bs
        from datetime import date, timedelta

        today = date.today().strftime("%Y-%m-%d")
        lg = bs.login()
        if lg.error_code != "0":
            logger.error(f"baostock 登录失败: {lg.error_msg}")
            return today
        try:
            rs = bs.query_trade_dates(
                start_date=(date.today() - timedelta(days=days_back)).strftime("%Y-%m-%d"),
                end_date=today,
            )
            last = today
            while rs.next():
                row = rs.get_row_data()  # [date, is_trading_day]
                if row[1] == "1":
                    last = row[0]
            return last
        except Exception as exc:
            logger.warning(f"获取最近交易日失败（{exc}），使用今天作为终点")
            return today
        finally:
            bs.logout()

    # ── 数据同步 ──

    def sync_today_bulk(self, only_symbols: set[str] | None = None) -> int:
        """单进程顺序通过 baostock 拉取增量数据（后复权），写入 SQLite。

        顺序拉取较慢但更稳，避免多进程高频请求触发 baostock 服务端限流。
        以最近交易日为增量终点，周末/节假日运行不会白查已最新的股票。

        only_symbols：非 None 时只同步这些股票（自选池日常增量用，约 2 分钟）；
        None 同步全市场（约 40 分钟，策略用不到时无需每日跑）。
        """
        from datetime import date, timedelta

        last_trade_date = self._get_last_trade_date()
        today_str = date.today().strftime("%Y-%m-%d")

        tasks = []
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT symbol, MAX(date) FROM stock_daily GROUP BY symbol"
            ).fetchall()

        if not rows:
            logger.warning("本地无股票数据，请先执行 --backfill")
            return 0

        skipped = 0
        for symbol, last_date in rows:
            if only_symbols is not None and symbol not in only_symbols:
                skipped += 1
                continue
            if last_date and last_date >= last_trade_date:
                continue
            start = last_trade_date
            if last_date:
                start = (date.fromisoformat(last_date) + timedelta(days=1)).strftime("%Y-%m-%d")
            tasks.append((symbol, self._to_baostock_code(symbol), start, last_trade_date))

        if not tasks:
            logger.info("所有股票已是最新，无需更新")
            return 0

        scope = f"自选池 {len(tasks)} 只" if only_symbols is not None else f"{len(tasks)} 只（全市场）"
        logger.info(f"需要更新 {scope}，单进程顺序拉取（每 100 只落库一次）...")

        def _write_rows(all_rows: list) -> int:
            df = pd.DataFrame(all_rows, columns=["symbol", "date", "open", "high", "low", "close", "volume", "turnover"])
            for col in ["open", "high", "low", "close", "volume", "turnover"]:
                df[col] = pd.to_numeric(df[col], errors="coerce")
            df = df.dropna(subset=["close"])
            df = df[df["volume"] > 0]
            if df.empty:
                return 0
            with sqlite3.connect(self.db_path) as conn:
                # INSERT OR REPLACE 原子覆盖 (symbol, date) 冲突行，不触碰本次未拉取的股票
                conn.executemany(
                    "INSERT OR REPLACE INTO stock_daily "
                    "(symbol, date, open, high, low, close, volume, turnover) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    df.itertuples(index=False, name=None),
                )
                conn.commit()
            return len(df)

        # 分批拉取+落库：中断后重跑时任务清单按库内 MAX(date) 重建，只补缺的股票
        batch_size = 100
        written = 0
        fail_count = 0
        for i in range(0, len(tasks), batch_size):
            all_rows, fails = _bs_fetch_batch(tasks[i:i + batch_size])
            fail_count += fails
            n = _write_rows(all_rows)
            written += n
            logger.info(
                f"进度 {min(i + batch_size, len(tasks))}/{len(tasks)}，"
                f"本批落库 {n} 条，失败 {fails} 只"
            )

        if fail_count:
            logger.warning(f"sync_today_bulk: {fail_count} 只股票拉取失败（已跳过），可重跑补全")

        logger.info(f"sync_today_bulk: 共写入 {written} 条数据")
        return written

    def backfill(self, symbols: list[str]) -> None:
        """通过 baostock 批量回填历史日 K 线数据（后复权）。

        容错机制：
        - 单只股票失败自动重试 3 次，间隔递增（2s/4s/8s）
        - 每 100 只股票自动重连 baostock（防止长连接超时）
        - 数据疑似截断（区间跨度大但行数极少）自动重试
        - 已入库的自动 skip，中断后可重跑续传
        - 回填终点取最近交易日，周末/节假日运行不会白查已最新的股票
        """
        import time
        from datetime import date, timedelta

        import baostock as bs

        today_str = date.today().strftime("%Y-%m-%d")
        max_retries = 3
        reconnect_interval = 100  # 每处理 N 只股票重连一次
        query_interval = 0.5      # 每次查询前的间隔（秒），降低请求频率防止超时

        def _login():
            lg = bs.login()
            if lg.error_code != "0":
                logger.error(f"baostock 登录失败: {lg.error_msg}")
                return False
            return True

        if not _login():
            return

        # 取最近交易日作为回填终点（周末/节假日运行不白查已最新的股票）
        last_trade_date = self._get_last_trade_date()
        if last_trade_date != today_str:
            logger.info(f"最近交易日为 {last_trade_date}，以它作为回填终点")

        success = 0
        skipped = 0
        failed = 0
        since_reconnect = 0

        try:
            for i, symbol in enumerate(symbols):
                last_date = self._get_last_date(symbol)
                if last_date and last_date >= last_trade_date:
                    skipped += 1
                    if (i + 1) % 500 == 0:
                        logger.info(
                            f"已处理 {i + 1}/{len(symbols)}，"
                            f"成功 {success} 跳过 {skipped} 失败 {failed}"
                        )
                    continue

                # 定期重连，防止长连接超时
                since_reconnect += 1
                if since_reconnect >= reconnect_interval:
                    bs.logout()
                    time.sleep(1)
                    if not _login():
                        logger.error("重连失败，终止回填")
                        return
                    since_reconnect = 0

                start = last_date or self.start_date
                if last_date:
                    start = (date.fromisoformat(last_date) + timedelta(days=1)).strftime("%Y-%m-%d")

                bs_code = self._to_baostock_code(symbol)

                # 限速：每次查询前等待，防止请求过密触发服务端超时
                time.sleep(query_interval)

                # 带重试的查询
                rows = []
                query_ok = False
                for attempt in range(max_retries):
                    try:
                        rs = bs.query_history_k_data_plus(
                            bs_code,
                            "date,open,high,low,close,volume,amount",
                            start_date=start,
                            end_date=last_trade_date,
                            frequency="d",
                            adjustflag="1",  # 后复权
                        )

                        if rs.error_code != "0":
                            raise RuntimeError(rs.error_msg)

                        rows = []
                        while rs.next():
                            rows.append(rs.get_row_data())

                        # 截断校验：区间跨度大但行数极少 => 长连接降级，
                        # 按失败重试（重连后恢复），避免静默写入残缺数据
                        span_days = (date.fromisoformat(last_trade_date) - date.fromisoformat(start)).days
                        if span_days > 10 and len(rows) <= 2:
                            raise RuntimeError(f"数据疑似截断：区间 {span_days} 天仅返回 {len(rows)} 行")

                        query_ok = True
                        break

                    except Exception as exc:
                        if attempt < max_retries - 1:
                            wait = 2 ** (attempt + 1)
                            logger.warning(
                                f"[{symbol}] 第{attempt + 1}次失败: {exc}，{wait}s 后重试"
                            )
                            time.sleep(wait)
                            # 重连 baostock
                            bs.logout()
                            time.sleep(1)
                            _login()
                        else:
                            logger.warning(f"[{symbol}] {max_retries}次重试均失败，跳过")

                if not query_ok:
                    failed += 1
                    continue

                if not rows:
                    skipped += 1
                    continue

                df = pd.DataFrame(rows, columns=rs.fields)
                for col in ["open", "high", "low", "close", "volume", "amount"]:
                    df[col] = pd.to_numeric(df[col], errors="coerce")
                df = df.dropna(subset=["close"])
                df = df[df["volume"] > 0]

                if df.empty:
                    skipped += 1
                    continue

                df["symbol"] = symbol
                df = df.rename(columns={"amount": "turnover"})
                df = df[["symbol", "date", "open", "high", "low", "close", "volume", "turnover"]]

                try:
                    with sqlite3.connect(self.db_path) as conn:
                        df.to_sql(
                            "stock_daily", conn, if_exists="append",
                            index=False, method="multi", chunksize=500,
                        )
                except sqlite3.IntegrityError:
                    pass

                success += 1

                if (i + 1) % 500 == 0:
                    logger.info(
                        f"已处理 {i + 1}/{len(symbols)}，"
                        f"成功 {success} 跳过 {skipped} 失败 {failed}"
                    )

        finally:
            bs.logout()

        logger.info(f"回填完成 — 成功: {success} | 跳过: {skipped} | 失败: {failed}")

    # ── 股票列表 ──

    def get_all_symbols(self) -> list[str]:
        """通过 baostock 获取全市场 A 股代码列表。"""
        import baostock as bs

        lg = bs.login()
        if lg.error_code != "0":
            logger.error(f"baostock 登录失败: {lg.error_msg}")
            return []

        try:
            rs = bs.query_stock_basic(code_name="", code="")
            symbols = []
            while rs.next():
                row = rs.get_row_data()
                code = row[0]           # "sh.600000" or "sz.000001"
                status = row[4]         # "1" = 上市
                stock_type = row[5]     # "1" = 股票
                if status == "1" and stock_type == "1":
                    symbols.append(code.split(".")[1])  # 提取纯数字代码
            logger.info(f"获取股票列表完成，共 {len(symbols)} 只")
            return symbols
        except Exception as e:
            logger.error(f"获取股票列表失败: {e}")
            return []
        finally:
            bs.logout()

    def get_local_symbols(self) -> list[str]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT DISTINCT symbol FROM stock_daily"
            ).fetchall()
        return [row[0] for row in rows]
