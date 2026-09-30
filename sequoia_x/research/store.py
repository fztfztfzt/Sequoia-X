"""DSA 报告本地索引。"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any


_STORE_LOCK = threading.RLock()


class ResearchReportStore:
    def __init__(self, path: str | Path = "data/research_reports.json") -> None:
        self.path = Path(path)

    def save(self, task_id: str, stock_code: str, report: dict[str, Any]) -> None:
        with _STORE_LOCK:
            records = self._load()
            records[task_id] = {
                "task_id": task_id,
                "stock_code": stock_code,
                "saved_at": datetime.now().astimezone().isoformat(),
                "report": report,
            }
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp_path.write_text(
                json.dumps(records, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp_path.replace(self.path)

    def get(self, task_id: str) -> dict[str, Any] | None:
        with _STORE_LOCK:
            return self._load().get(task_id)

    def latest_for_stock(self, stock_code: str) -> dict[str, Any] | None:
        with _STORE_LOCK:
            matches = [
                item for item in self._load().values()
                if item.get("stock_code") == stock_code
            ]
        if not matches:
            return None
        return max(matches, key=lambda item: str(item.get("saved_at") or ""))

    def _load(self) -> dict[str, dict[str, Any]]:
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return value if isinstance(value, dict) else {}
