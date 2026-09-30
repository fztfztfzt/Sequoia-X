"""Daily Stock Analysis REST 客户端。"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any


class DsaClientError(RuntimeError):
    """DSA 服务调用失败。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload or {}


@dataclass(frozen=True)
class DsaClient:
    base_url: str = "http://127.0.0.1:8000"
    timeout: float = 10.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "base_url", self.base_url.rstrip("/"))

    def health(self) -> dict[str, Any]:
        try:
            payload = self._request("GET", "/api/health")
        except DsaClientError as exc:
            return {
                "available": False,
                "base_url": self.base_url,
                "error": str(exc),
            }
        return {
            "available": True,
            "base_url": self.base_url,
            "service": payload,
        }

    def submit_analysis(
        self,
        stock_code: str,
        *,
        stock_name: str | None = None,
        report_type: str = "detailed",
        analysis_phase: str = "auto",
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "stock_code": stock_code,
            "report_type": report_type,
            "async_mode": True,
            "analysis_phase": analysis_phase,
            "selection_source": "autocomplete" if stock_name else "manual",
            "notify": False,
            "report_language": "zh",
        }
        if stock_name:
            body["stock_name"] = stock_name
            body["original_query"] = stock_name
        return self._request("POST", "/api/v1/analysis/analyze", body)

    def get_task(self, task_id: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(task_id, safe="")
        return self._request("GET", f"/api/v1/analysis/status/{encoded}")

    def get_report(self, query_id: str) -> dict[str, Any]:
        encoded = urllib.parse.quote(query_id, safe="")
        return self._request("GET", f"/api/v1/history/{encoded}")

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        data = None
        headers = {"Accept": "application/json", "User-Agent": "Sequoia-X/2.0"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            detail: Any = None
            try:
                detail = json.loads(raw)
                message = detail.get("message") or detail.get("detail") or detail.get("error")
            except (json.JSONDecodeError, AttributeError):
                message = raw.strip()
            raise DsaClientError(
                f"DSA HTTP {exc.code}: {message or exc.reason}",
                status_code=exc.code,
                payload=detail if isinstance(detail, dict) else None,
            ) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise DsaClientError(f"DSA 服务不可用: {reason}") from exc
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise DsaClientError("DSA 返回了非 JSON 响应") from exc
        if not isinstance(value, dict):
            raise DsaClientError("DSA 返回了无效的响应结构")
        return value
