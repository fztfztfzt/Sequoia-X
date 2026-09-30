"""DSA 研究服务集成测试。"""

import json
import urllib.error
from io import BytesIO

import pytest

from sequoia_x.research.dsa_client import DsaClient, DsaClientError
from sequoia_x.research.store import ResearchReportStore


class FakeResponse:
    def __init__(self, payload: dict) -> None:
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self) -> bytes:
        return json.dumps(self.payload, ensure_ascii=False).encode("utf-8")


def test_submit_analysis_disables_dsa_notification(monkeypatch) -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["body"] = json.loads(request.data.decode("utf-8"))
        return FakeResponse({"task_id": "task-1", "status": "pending"})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    result = DsaClient("http://localhost:8000/", 3).submit_analysis(
        "600519", stock_name="贵州茅台"
    )

    assert result["task_id"] == "task-1"
    assert captured["url"].endswith("/api/v1/analysis/analyze")
    assert captured["timeout"] == 3
    assert captured["body"]["async_mode"] is True
    assert captured["body"]["notify"] is False
    assert captured["body"]["report_language"] == "zh"


def test_get_task_queries_requested_task(monkeypatch) -> None:
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        return FakeResponse({"task_id": "wanted", "status": "completed", "progress": 100})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    task = DsaClient().get_task("wanted/id")

    assert task["status"] == "completed"
    assert captured["url"].endswith("/api/v1/analysis/status/wanted%2Fid")


def test_health_degrades_when_service_is_unavailable(monkeypatch) -> None:
    def unavailable(*_args, **_kwargs):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr("urllib.request.urlopen", unavailable)
    health = DsaClient().health()

    assert health["available"] is False
    assert "connection refused" in health["error"]


def test_http_error_preserves_dsa_payload(monkeypatch) -> None:
    body = json.dumps({"error": "duplicate_task", "existing_task_id": "task-old"}).encode()

    def conflict(*_args, **_kwargs):
        raise urllib.error.HTTPError(
            "http://localhost/analyze", 409, "Conflict", {}, BytesIO(body)
        )

    monkeypatch.setattr("urllib.request.urlopen", conflict)
    with pytest.raises(DsaClientError) as exc_info:
        DsaClient().submit_analysis("600519")

    assert exc_info.value.status_code == 409
    assert exc_info.value.payload["existing_task_id"] == "task-old"


def test_report_store_round_trip_and_latest(tmp_path) -> None:
    store = ResearchReportStore(tmp_path / "reports.json")
    store.save("task-1", "600519", {"summary": {"analysis_summary": "first"}})
    store.save("task-2", "000858", {"summary": {"analysis_summary": "other"}})
    store.save("task-3", "600519", {"summary": {"analysis_summary": "latest"}})

    assert store.get("task-1")["stock_code"] == "600519"
    latest = store.latest_for_stock("600519")
    assert latest["task_id"] == "task-3"
    assert latest["report"]["summary"]["analysis_summary"] == "latest"


def test_config_path_rejects_traversal(monkeypatch, tmp_path) -> None:
    import backtest_web

    monkeypatch.setattr(backtest_web, "CONFIG_DIR", tmp_path)

    assert backtest_web._config_path("../../data/research_reports") is None
    assert backtest_web._config_path(r"..\research_reports") is None
    assert backtest_web._config_path("定档-v7.json") == tmp_path / "定档-v7.json"


def test_web_research_analyze_reuses_duplicate_task(monkeypatch) -> None:
    import backtest_web

    class FakeClient:
        def submit_analysis(self, *_args, **_kwargs):
            raise DsaClientError(
                "duplicate",
                status_code=409,
                payload={"existing_task_id": "task-old"},
            )

    monkeypatch.setattr(backtest_web, "_dsa_client", lambda: FakeClient())
    result = backtest_web.research_analyze({"stock_code": "600519"})

    assert result["task_id"] == "task-old"
    assert result["duplicate"] is True


def test_web_research_task_caches_completed_report(monkeypatch, tmp_path) -> None:
    import backtest_web

    report = {"summary": {"analysis_summary": "研究完成"}}

    class FakeClient:
        def get_task(self, task_id):
            return {
                "task_id": task_id,
                "status": "completed",
                "result": {"stock_code": "600519", "report": report},
            }

        def get_report(self, task_id):
            raise AssertionError("status 响应已有报告时不应再次查询历史接口")

    store = ResearchReportStore(tmp_path / "reports.json")
    monkeypatch.setattr(backtest_web, "_dsa_client", lambda: FakeClient())
    monkeypatch.setattr(backtest_web, "RESEARCH_STORE", store)

    result = backtest_web.research_task("task-1")

    assert result["report"] == report
    assert store.get("task-1")["report"] == report
