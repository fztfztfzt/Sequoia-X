"""行情增量快照导出/导入，供 git 跟踪（主库 552MB 不进 git）。

用法：
  python scripts/export_incremental.py                     # 导出库内最新交易日的全市场日线
  python scripts/export_incremental.py --date 2026-12-10   # 补导出指定交易日（漏跑时用）
  python scripts/export_incremental.py --import            # 把 data/incremental/*.csv.gz 灌回主库

产物：data/incremental/YYYYMMDD.csv.gz（约 100 KB/日），由 scripts/fullsync_nightly.ps1
在每次 full-sync 之后自动调用。跨机重建：git clone 后执行 --import 重放增量，
或直接 --backfill 拉全量历史（约 12 分钟）。
"""

import argparse
import csv
import gzip
import io
import sqlite3
import sys
from pathlib import Path

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sequoia_x.core.config import get_settings  # noqa: E402

COLUMNS = ["symbol", "date", "open", "high", "low", "close", "volume", "turnover"]


def export_day(db: Path, out_dir: Path, day: str) -> None:
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        rows = conn.execute(
            f"SELECT {', '.join(COLUMNS)} FROM stock_daily WHERE date = ? ORDER BY symbol",
            (day,),
        ).fetchall()
    if not rows:
        print(f"{day} 库内无数据，跳过")
        return
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{day.replace('-', '')}.csv.gz"
    # mtime=0 固定 gzip 头部时间戳：同一天重跑产出字节一致的快照，避免 git 里堆积等价 blob
    with gzip.GzipFile(filename=str(out), mode="wb", mtime=0) as gz, io.TextIOWrapper(
        gz, encoding="utf-8", newline=""
    ) as fh:
        writer = csv.writer(fh)
        writer.writerow(COLUMNS)
        writer.writerows(rows)
    print(f"导出 {out}：{len(rows)} 行，{out.stat().st_size / 1024:.1f} KB")


def import_all(db: Path, in_dir: Path) -> None:
    files = sorted(in_dir.glob("*.csv.gz"))
    if not files:
        print(f"{in_dir} 下无增量文件")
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
    parser.add_argument("--import", dest="do_import", action="store_true", help="把增量文件灌回主库")
    args = parser.parse_args()

    db = Path(get_settings().db_path)
    in_dir = db.parent / "incremental"

    if args.do_import:
        import_all(db, in_dir)
        return

    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        day = args.date or conn.execute("SELECT MAX(date) FROM stock_daily").fetchone()[0]
    export_day(db, in_dir, day)


if __name__ == "__main__":
    main()
