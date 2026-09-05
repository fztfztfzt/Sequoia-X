"""WxPusher 微信推送测试。"""

import json
import logging
from unittest.mock import MagicMock, patch

import pytest
from hypothesis import given, settings as h_settings
from hypothesis import strategies as st

from sequoia_x.core.config import Settings
from sequoia_x.notify.wxpusher import WxPusherNotifier


def make_settings(app_token: str = "", uids: str = "", topic_ids: str = "") -> Settings:
    return Settings(
        db_path="data/test.db",
        start_date="2024-01-01",
        feishu_webhook_url="https://example.com/default",
        wxpusher_app_token=app_token,
        wxpusher_uids=uids,
        wxpusher_topic_ids=topic_ids,
        kim_gateway_url="",  # 测试禁用 Kim 通道，避免真实网络请求
        kim_username="",
    )


@pytest.fixture(autouse=True)
def _no_baostock(monkeypatch) -> None:
    """测试中屏蔽 baostock 网络调用（股票名称直接按代码回填）。"""
    from sequoia_x.notify.kim import KimNotifier

    for cls in (WxPusherNotifier, KimNotifier):
        monkeypatch.setattr(
            cls,
            "_get_stock_names",
            staticmethod(lambda symbols: {s: s for s in symbols}),
        )


# 属性：未配置 appToken 时跳过发送，不发 HTTP 请求
@given(app_token=st.just(""), uids=st.lists(st.text(min_size=5), min_size=1).map(lambda x: ",".join(x)))
@h_settings(max_examples=10)
def test_missing_app_token_skips(app_token: str, uids: str) -> None:
    settings = make_settings(app_token=app_token, uids=uids)
    notifier = WxPusherNotifier(settings)

    with patch("requests.post") as mock_post:
        ok = notifier.send(symbols=["000001"], strategy_name="Test")

    assert ok is False
    mock_post.assert_not_called()


# 属性：配置了 appToken 后，POST 到 WxPusher API 且请求体包含 uids 与选股结果
# uid 字符集排除逗号：避免 join/split 不幂等导致断言失败
@given(uids=st.lists(st.text(min_size=5, alphabet="abcdefghijklmnopqrstuvwxyz0123456789"), min_size=1).map(lambda x: ",".join(x)))
@h_settings(max_examples=10)
def test_send_posts_to_wxpusher(uids: str) -> None:
    settings = make_settings(app_token="AT_TEST", uids=uids)
    notifier = WxPusherNotifier(settings)

    with patch("requests.post") as mock_post:
        mock_post.return_value = MagicMock(status_code=200)
        mock_post.return_value.json.return_value = {"code": 1000, "msg": "ok"}
        ok = notifier.send(symbols=["000001", "600519"], strategy_name="TestStrategy")

    assert ok is True
    url = mock_post.call_args.args[0] if mock_post.call_args.args else mock_post.call_args.kwargs.get("url")
    assert url == "https://wxpusher.zjiecode.com/api/send/message"

    payload = mock_post.call_args.kwargs.get("json") or mock_post.call_args.args[1]
    assert payload["appToken"] == "AT_TEST"
    assert payload["uids"] == [u.strip() for u in uids.split(",")]
    assert payload["contentType"] == 3  # markdown
    assert "000001" in payload["content"]
    assert "600519" in payload["content"]


# 属性：WxPusher 返回非 1000 时视为失败
# deadline=None：失败重试含 sleep(2s/4s)，远超 hypothesis 默认 200ms 时限
@given(code=st.integers(min_value=1001, max_value=9999))
@h_settings(max_examples=10, deadline=None)
def test_wxpusher_non_1000_is_failure(code: int) -> None:
    settings = make_settings(app_token="AT_TEST", uids="UID_TEST")
    notifier = WxPusherNotifier(settings)

    with patch("requests.post") as mock_post:
        mock_post.return_value = MagicMock(status_code=200)
        mock_post.return_value.json.return_value = {"code": code, "msg": "boom"}
        ok = notifier.send(symbols=["000001"], strategy_name="Test")

    assert ok is False
