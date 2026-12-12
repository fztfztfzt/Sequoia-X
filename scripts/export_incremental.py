"""行情快照导出/导入，供 git 跟踪（主库 393MB 不进 git）。

用法：
  python scripts/export_incremental.py                     # 导出库内最新交易日的全市场日线
  python scripts/export_incremental.py --date 2026-12-10   # 补导出指定交易日（漏跑时用）
  python scripts/export_incremental.py --month 2026-11     # 导出整月
  python scripts/export_incremental.py --all-months        # 补齐全部已结束自然月（夜间脚本调用）
  python scripts/export_incremental.py --import            # 把 data/incremental/ 下所有快照灌回主库

产物：
  data/incremental/YYYYMMDD.csv.gz        日快照，约 227KB/日，仅手工补导出时产生
  data/incremental/monthly/YYYYMM.csv.gz  月快照，约 4MB/月，入库 git 的唯一来源

git 同步节奏：每月一次。夜间脚本调 --all-months，导出所有已结束自然月的快照；
快照字节稳定（gzip mtime 固定），重复执行不产生新提交，月初首次运行自动补上上月。

跨机重建：git clone 后 --import 重放全部快照（约 400 万行，90 秒），
或直接 --backfill 从 baostock 拉全量历史（约 12 分钟）。
"""

import argparse
import csv
import gzip
import io
import sqlite3
import sys
from datetime import date
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sequoia_x.core.config import get_settings  # noqa: E402

COLUMNS = ["symbol", "date", "open", "high", "low", "close", "volume", "turnover"]


def _dump(db: Path, sql: str, params: tuple, out: Path, label: str) -> None:
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        rows = conn.execute(sql, params).fetchall()
    if not rows:
        print(f"{label} 库内无数据，跳过")
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    # mtime=0 固定 gzip 头部时间戳：同一区间重跑产出字节一致，避免 git 里堆积等价 blob
    with gzip.GzipFile(filename=str(out), mode="wb", mtime=0) as gz, io.TextIOWrapper(
        gz, encoding="utf-8", newline=""
    ) as fh:
        writer = csv.writer(fh)
        writer.writerow(COLUMNS)
        writer.writerows(rows)
    print(f"导出 {out}：{len(rows)} 行，{out.stat().st_size / 1024 / 1024:.2f} MB")


def export_day(db: Path, in_dir: Path, day: str) -> None:
    _dump(
        db,
        f"SELECT {', '.join(COLUMNS)} FROM stock_daily WHERE date = ? ORDER BY symbol",
        (day,),
        in_dir / f"{day.replace('-', '')}.csv.gz",
        day,
    )


def export_month(db: Path, in_dir: Path, month: str) -> None:
    _dump(
        db,
        f"SELECT {', '.join(COLUMNS)} FROM stock_daily WHERE date LIKE ? ORDER BY date, symbol",
        (f"{month}%",),
        in_dir / "monthly" / f"{month.replace('-', '')}.csv.gz",
        month,
    )


def import_all(db: Path, in_dir: Path) -> None:
    files = sorted(in_dir.rglob("*.csv.gz"))
    if not files:
        print(f"{in_dir} 下无快照文件")
        return
    placeholders = ", ".join("?" * len(COLUMNS))
    total = 0
    with sqlite3.connect(db) as conn:
        for f in files:
            with gzip.open(f, "rt", encoding="utf-8", newline="") as fh:
                reader = csv.reader(fh)
                next(reader)
                rows = [tuple(row) for row in reader]
            conn.executemany(
                f"INSERT OR REPLACE INTO stock_daily ({', '.join(COLUMNS)}) VALUES ({placeholders})",
                rows,
            )
            print(f"{f.name}：{len(rows)} 行")
            total += len(rows)
    print(f"导入完成，共 {total} 行")


def main() -> None:
    parser = argparse.ArgumentParser(description="行情增量快照导出/导入（供 git 跟踪）")
    parser.add_argument("--date", help="导出日期 YYYY-MM-DD，缺省为库内最新交易日")
    parser.add_argument("--month", help="导出整月 YYYY-MM")
    parser.add_argument("--all-months", action="store_true", help="补齐全部已结束自然月（当月不完整，跳过）")
    parser.add_argument("--import", dest="do_import", action="store_true", help="把快照灌回主库")
    args = parser.parse_args()

    db = Path(get_settings().db_path)
    in_dir = db.parent / "incremental"

    if args.do_import:
        import_all(db, in_dir)
        return

    if args.all_months:
        current = date.today().strftime("%Y-%m")
        with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
            months = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT substr(date, 1, 7) FROM stock_daily "
                    "WHERE substr(date, 1, 7) < ? ORDER BY 1",
                    (current,),
                )
            ]
        for month in months:
            export_month(db, in_dir, month)
        return

    if args.month:
        export_month(db, in_dir, args.month)
        return

    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        day = args.date or conn.execute("SELECT MAX(date) FROM stock_daily").fetchone()[0]
    export_day(db, in_dir, day)


if __name__ == "__main__":
    main()
