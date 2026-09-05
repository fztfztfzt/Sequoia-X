"""Kim 网关推送测试。"""

from unittest.mock import MagicMock, patch

import pytest
from hypothesis import given, settings as h_settings
from hypothesis import strategies as st

from sequoia_x.core.config import Settings
from sequoia_x.notify.kim import KimNotifier


def make_settings(gateway: str = "", username: str = "") -> Settings:
    return Settings(
        db_path="data/test.db",
        start_date="2024-01-01",
        feishu_webhook_url="https://example.com/default",
        kim_gateway_url=gateway,
        kim_username=username,
    )


@pytest.fixture(autouse=True)
def _no_baostock(monkeypatch) -> None:
    """测试中屏蔽 baostock 网络调用（股票名称直接按代码回填）。"""
    monkeypatch.setattr(
        KimNotifier,
        "_get_stock_names",
        staticmethod(lambda symbols: {s: s for s in symbols}),
    )


# 属性：未配置网关或用户名时跳过发送，不发 HTTP 请求
@given(gateway=st.just(""), username=st.text(min_size=1))
@h_settings(max_examples=10)
def test_missing_config_skips(gateway: str, username: str) -> None:
    settings = make_settings(gateway=gateway, username=username)
    notifier = KimNotifier(settings)

    with patch("requests.post") as mock_post:
        ok = notifier.send(symbols=["000001"], strategy_name="Test")

    assert ok is False
    mock_post.assert_not_called()


# 属性：配置完整后，POST 到网关且请求体包含 send_type=username 与目标
@given(username=st.text(min_size=3))
@h_settings(max_examples=10)
def test_send_posts_to_gateway(username: str) -> None:
    settings = make_settings(gateway="http://172.28.212.159:5000", username=username)
    notifier = KimNotifier(settings)

    with patch("requests.post") as mock_post:
        mock_post.return_value = MagicMock(status_code=200, text="ok")
        ok = notifier.send(symbols=["000001", "600519"], strategy_name="TestStrategy")

    assert ok is True
    url = mock_post.call_args.args[0] if mock_post.call_args.args else mock_post.call_args.kwargs.get("url")
    assert url == "http://172.28.212.159:5000/openapi_transfer/send_msg"

    payload = mock_post.call_args.kwargs.get("json") or mock_post.call_args.args[1]
    assert payload["send_type"] == "username"
    assert payload["send_id"] == username
    assert "000001" in payload["msg"]
    assert "600519" in payload["msg"]


# 属性：网关非 ok 响应视为失败
@given(username=st.text(min_size=3))
@h_settings(max_examples=10, deadline=None)
def test_non_ok_response_is_failure(username: str) -> None:
    settings = make_settings(gateway="http://172.28.212.159:5000", username=username)
    notifier = KimNotifier(settings)

    with patch("requests.post") as mock_post:
        mock_post.return_value = MagicMock(status_code=500, text="boom")
        ok = notifier.send(symbols=["000001"], strategy_name="Test")

    assert ok is False
